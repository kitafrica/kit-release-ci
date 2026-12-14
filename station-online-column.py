"""Use the distribution-authenticated Percona online schema tool for this one busy table.

The caller supplies root, www-data or fixture connections in a private defaults file and a
bounded temporary tools directory. The original cashier continues using its normal table.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time
import urllib.request

_debs={
    'percona-toolkit':('pool/universe/p/percona-toolkit/percona-toolkit_3.7.1-2_amd64.deb',22159396,'4eef7ce4337ad7d7bd65f398d215d922f925711123d6550063871e3c1247cf44'),
    'libdbd-mysql-perl':('pool/universe/libd/libdbd-mysql-perl/libdbd-mysql-perl_4.053-1ubuntu1_amd64.deb',89066,'cfc7d833d0eacba39215eb3717da69bceef29b868d3eb52929cc92d7d0bf5fc5'),
    'libmysqlclient24':('pool/main/m/mysql-8.4/libmysqlclient24_8.4.13.1-0ubuntu0.26.04.1_amd64.deb',1256824,'832bb64981ff6acfd0ffd36617cdbf53634902115dd3e1b5dc2d7e8863e68b9d'),
}
def unpack_online_tools(root):
    assert root.resolve(strict=True)==root and root.stat().st_uid==0 and not root.stat().st_mode&0o022
    assets=root/'packages';assets.mkdir(mode=0o755)
    files=root/'tool';files.mkdir(mode=0o755)
    for name,(filename,size,digest) in _debs.items():
        meta=subprocess.check_output(['apt-cache','show',name],text=True)
        assert any(('Filename: '+filename) in entry.splitlines() and ('SHA256: '+digest) in entry.splitlines()
                   and ('Size: '+str(size)) in entry.splitlines() for entry in meta.split('\n\n'))
        archive=assets/filename.split('/')[-1]
        with urllib.request.urlopen('https://archive.ubuntu.com/ubuntu/'+filename,timeout=25) as response:
            data=response.read(size+1)
        assert len(data)==size and hashlib.sha256(data).hexdigest()==digest
        archive.write_bytes(data)
        subprocess.run(['dpkg-deb','--extract',archive,files],check=True,stdout=subprocess.DEVNULL)
    bin=files/'usr/bin/pt-online-schema-change'
    lib=files/'usr/lib/x86_64-linux-gnu'
    driver,=[p.parent for p in (lib/'perl5').glob('*/DBD/mysql.pm')]
    env={'PATH':'/usr/bin:/bin','LD_LIBRARY_PATH':str(lib),'PERL5LIB':str(driver.parent),'HOME':'/var/www','LC_ALL':'C'}
    prefix=['runuser','-u','www-data','--','env','-i',*(k+'='+v for k,v in env.items())]
    result=subprocess.check_output([*prefix,str(bin),'--version'],text=True)
    assert '3.7.1' in result
    return [*prefix,str(bin)]

def widen_online(binary, settings, database, topology, table='pos_kot_line_progress'):
    assert re.fullmatch(r'[A-Za-z0-9_]+',database) and table=='pos_kot_line_progress'
    assert settings.resolve(strict=True)==settings and settings.stat().st_mode&0o077==0
    # The schema-scoped service account cannot SHOW SLAVE STATUS. The existing DBA
    # connection has independently checked replication on this exact server. In this
    # pinned tool, --force also pertains to --where and foreign-key mode 'none';
    # neither is present in this fixed, full-table command.
    assert topology==dict(same_server=True,source_channels=0,attached_replicas=0,binlog_senders=0)
    base=[*binary,'--defaults-file='+str(settings),'--no-version-check','--recursion-method=none',
          '--force','--alter-foreign-keys-method=auto','--set-vars=lock_wait_timeout=2,innodb_lock_wait_timeout=2',
          '--check-interval=1','--chunk-time=0.08','--max-load=Threads_running=12',
          '--critical-load=Threads_running=28','--progress=time,15','--alter',
          'MODIFY COLUMN printed_qty DECIMAL(25,9) NULL DEFAULT NULL']
    summary={}
    for option in ('--dry-run','--execute'):
        t=time.monotonic()
        # Connection options and auth material are private to the scoped defaults file.
        res=subprocess.run([*base,option,'D='+database+',t='+table],capture_output=True,timeout=480)
        if res.returncode:
            redact=lambda text: re.sub(r'[A-Za-z0-9_.-]+@[A-Za-z0-9_.-]+','[DB user]',text).replace(database,'[DB]')
            raise RuntimeError('Online width change '+option+' failed: '+redact((res.stderr+res.stdout).decode(errors='replace')[-1400:]))
        output=(res.stdout+res.stderr).decode(errors='replace')
        phrase='Successfully altered' if option=='--execute' else 'not altered'
        assert phrase.lower() in output.lower(),option
        summary[option]=dict(elapsed_seconds=round(time.monotonic()-t,3),completed=True)
    return summary
