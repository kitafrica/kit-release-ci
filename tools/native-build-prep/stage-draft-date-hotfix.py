import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import pwd
import shutil
import socket
import stat
import subprocess
import sys
import time
import urllib.request


OLD = '6fb048499bc4112c5f86fbb929ba4f2c7c2630e4'
NEW = 'd2ecb70892ec2f0ad1658424fb499c1404184cbf'
CTRL = Path('/root/kit-native-control-' + NEW)
PRIOR = Path('/root/kit-native-control-' + OLD)
RELEASES = Path('/opt/apps/kit-direct-releases')
RUNTIME = Path('/opt/apps/kit-direct-runtime')
UNITS = Path('/etc/systemd/system')


def need(condition, reason):
    if not condition:
        raise ValueError(reason)


def rewrite(text):
    need(OLD in text and NEW not in text, 'Expected retained identity only')
    return text.replace(OLD, NEW).replace(OLD[:8], NEW[:8]).replace('127.0.0.1:9198', '127.0.0.1:9199').replace('127.0.0.1:19198','127.0.0.1:19199')


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def write(path, body, mode=0o644):
    with path.open('xb') as stream:
        stream.write(body)
        os.fchmod(stream.fileno(),mode)


def root_input(path):
    info = path.lstat()
    need(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,'Untrusted retained input')


def stage():
    old = RELEASES / ('v8-'+OLD)
    new = RELEASES / ('v8-'+NEW)
    proof = json.loads((CTRL/'direct-target-artifact-verified.json').read_bytes())
    need(proof['source'] == NEW and proof['direct_artifact_verified'] is True,'Missing independently verified package')
    artifact = CTRL/'ci-run-44492288082/unpacked/artifacts'/new.name
    need(artifact.resolve(strict=True) == artifact and old.resolve(strict=True) == old,'Unexpected release location')
    need((artifact/'DEPLOYED_COMMIT').read_text().strip()==NEW and (old/'DEPLOYED_COMMIT').read_text().strip()==OLD,'Invalid deployment markers')
    receipt = json.loads(next(PRIOR.glob('native-candidate-audit.*/candidate-spec.json')).read_bytes())
    spec = receipt['release']
    links = spec['external_symlinks']
    need(set(links)=={'bootstrap/cache','storage/framework','public/download','public/downloads','storage/app','storage/logs'},'Unexpected retained bindings')
    need(set(spec['protected_files'])=={'storage/oauth-private.key','storage/oauth-public.key'},'Unexpected protected files')
    protected = {'.env':spec['env_sha256'],**spec['protected_files']}
    inventory=json.loads((artifact.parents[1]/'production-evidence/artifact.inventory.json').read_bytes())['files']
    for name,digest in protected.items():
        root_input(old/name)
        need(sha(old/name)==digest,'Retained protected input differs')
        if os.path.lexists(artifact/name):
            need(name=='storage/oauth-public.key' and inventory[name]['type']=='file' and not (artifact/name).is_symlink() and
                 sha(artifact/name)==inventory[name]['sha256'],'Unexpected protected-file placeholder')
    for name,target in links.items():
        need((old/name).is_symlink() and os.readlink(old/name)==target and Path(target).is_dir(),'Retained runtime binding differs')
        if os.path.lexists(artifact/name):
            need((artifact/name).is_dir() and not (artifact/name).is_symlink(),'Invalid immutable placeholder')
    need((old/'public/uploads').samefile('/opt/apps/kit/public/uploads'),'Retained uploads are not persistent')
    need(subprocess.check_output(['systemctl','is-active','kit-pos-fpm@'+OLD],text=True).strip()=='active','Expected live FPM')
    for port in (9199,19199):
        with socket.socket() as probe: probe.bind(('127.0.0.1',port))
    cfg = Path('/etc/kit-pos/native') / new.name
    mount_name = subprocess.check_output(['systemd-escape','--path','--suffix=mount',new/'public/uploads'],text=True).strip()
    names = [mount_name]+[f'kit-pos-{role}@{NEW}.service' for role in ('fpm','worker','push-worker','mobile-store','scheduler')]
    runtime = RUNTIME/new.name
    originals = CTRL/'candidate-unbound-originals'
    for target in [new,runtime,cfg,originals,*(UNITS/name for name in names)]:
        need(not os.path.lexists(target),'Candidate staging path already exists: '+target.name)
    configs = {}
    for path,digest in receipt['runtime']['fpm_config_sha256'].items():
        root_input(Path(path))
        need(sha(Path(path))==digest,'Live FPM configuration differs from the audited baseline')
    need(OLD.encode() not in (old/'.env').read_bytes(),'Environment contains retained release-specific paths')
    for name in names:
        prior = UNITS/name.replace(NEW,OLD)
        root_input(prior)
        configs[UNITS/name] = rewrite(prior.read_text())
    for name in ('php-fpm.conf','pool.conf'):
        prior = cfg.parent/old.name/name
        root_input(prior)
        configs[cfg/name] = rewrite(prior.read_text())
    need('127.0.0.1:9199' in configs[cfg/'pool.conf'] and mount_name in configs[UNITS/f'kit-pos-fpm@{NEW}.service'],'Candidate FPM isolation differs')
    artifact.rename(new)
    originals.mkdir(mode=0o700)
    account = pwd.getpwnam('www-data')
    for relative in ('','bootstrap-cache','storage-framework','storage-framework/views','storage-framework/sessions','storage-framework/cache','storage-framework/cache/data','storage-framework/testing'):
        path=runtime/relative
        path.mkdir(mode=0o750)
        os.chown(path,account.pw_uid,account.pw_gid)
    for name,target in links.items():
        path=new/name
        if path.exists():path.rename(originals/name.replace('/','--'))
        path.symlink_to(target.replace(OLD,NEW),target_is_directory=True)
    for name,digest in protected.items():
        path=new/name
        if path.exists():path.rename(originals/name.replace('/','--'))
        write(path,(old/name).read_bytes(),0o640)
        os.chown(path,0,account.pw_gid)
        need(sha(path)==digest,'Private binding changed while staged')
    for name in ('services.php','packages.php'):
        file=runtime/'bootstrap-cache'/name
        shutil.copyfile(originals/'bootstrap--cache'/name,file)
        os.chown(file,account.pw_uid,account.pw_gid)
        file.chmod(0o640)
    cfg.mkdir(mode=0o755)
    for file,body in configs.items():write(file,body.encode())
    if not (new/'public/uploads').exists(): (new/'public/uploads').mkdir(mode=0o755)
    with (CTRL/'candidate-private-warm.log').open('xb') as log:
        php=Path(receipt['runtime']['php_bin'])
        def run(args):subprocess.run(args,cwd=new,stdout=log,stderr=subprocess.STDOUT,check=True,timeout=150)
        run(['systemctl','daemon-reload'])
        run(['systemctl','start',mount_name])
        need((new/'public/uploads').samefile(old/'public/uploads'),'Candidate upload mount differs')
        for command in ('config:cache','route:cache'):
            run(['runuser','-u','www-data','--','env','-i','PATH=/usr/bin:/bin','HOME=/tmp',php,'artisan',command,'--no-interaction'])
        run([receipt['runtime']['fpm_bin'],'-t','-y',cfg/'php-fpm.conf'])
        run(['systemctl','start',f'kit-pos-fpm@{NEW}.service'])
    print('Candidate FPM staged; public routes, workers and scheduler remain unchanged.')


def audit():
    retained=json.loads(next(PRIOR.glob('native-candidate-audit.*/candidate-spec.json')).read_bytes())
    spec=json.loads(rewrite(json.dumps(retained)))
    service=f'kit-pos-fpm@{NEW}.service'
    need(subprocess.check_output(['systemctl','is-active',service],text=True).strip()=='active','Candidate not running')
    root=RELEASES/('v8-'+NEW)
    directory=CTRL/'private-readiness'
    directory.mkdir(mode=0o700)
    endpoint=directory/'candidate-readiness.conf'
    write(endpoint,rewrite((PRIOR/'release-preparation/candidate-readiness.conf').read_text()).encode())
    spec['nginx']['config']=str(endpoint)
    spec['http'][0]['url']='http://127.0.0.1:19199/api/health'
    spec['release']['tree']='813cd87d1e625c957160754e9a78fc13ebfe40b2'
    tool=CTRL/'validated-source/deploy/production/kit-v8-native-runtime.py'
    loader=importlib.util.spec_from_file_location('native_runtime',tool)
    runtime=importlib.util.module_from_spec(loader)
    loader.loader.exec_module(runtime)
    spec['release']['sha256']=runtime.release_digest(root,spec['release']['external_mounts'])
    for path in spec['runtime']['fpm_config_sha256']:
        spec['runtime']['fpm_config_sha256'][path]=sha(Path(path))
    document=directory/'candidate-spec.json'
    write(document,json.dumps(spec,sort_keys=True).encode(),0o400)
    nginx=directory/'private-master.conf'
    write(nginx,f'user www-data; worker_processes 1; pid {directory}/nginx.pid; error_log {directory}/nginx.log; events {{ worker_connections 64; }} http {{ include /etc/nginx/mime.types; access_log off; include {endpoint}; }}'.encode())
    command=['/usr/sbin/nginx','-c',str(nginx)]
    subprocess.run([*command,'-t'],check=True)
    subprocess.run(command,check=True)
    try:
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for attempt in range(8):
            try:
                request=urllib.request.Request(spec['http'][0]['url'],headers={'Host':'pos.kit.africa'})
                with opener.open(request,timeout=10) as response:
                    need(response.status==200 and response.headers['X-Kit-Release']==NEW and json.load(response)['ok'] is True,'Private health identity differs')
                break
            except OSError:
                if attempt==7:raise
                time.sleep(1)
        out=subprocess.check_output(['/usr/bin/python3','-I','-S','-B',str(tool),'audit','--spec',str(document)],timeout=480)
        result=json.loads(out)
        need(result['mode']=='candidate' and result['status']=='candidate_only','Candidate audit did not pass')
        write(directory/'candidate-proof.json',out,0o400)
        print('Private candidate HTTP, FPM, artifact and routing audit passed.')
    finally:
        subprocess.run([*command,'-s','quit'],check=True)


if __name__=='__main__':
    need(os.geteuid()==0,'Root target operator required')
    os.umask(0o022)
    with open('/run/lock/kit-v8-production-release.lock','a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        need(sys.argv[1:] in (['stage'],['audit']),'Expected stage or audit')
        (stage if sys.argv[1]=='stage' else audit)()
