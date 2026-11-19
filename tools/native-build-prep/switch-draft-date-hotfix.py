import fcntl
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import time
from http.client import HTTPConnection


OLD='6fb048499bc4112c5f86fbb929ba4f2c7c2630e4'
NEW='d2ecb70892ec2f0ad1658424fb499c1404184cbf'
CTRL=Path('/root/kit-native-control-'+NEW)
PRIOR=Path('/root/kit-native-control-'+OLD)
DIR=CTRL/'public-handoff'
ROLES=('scheduler','worker','push-worker','mobile-store')
PY=['/usr/bin/python3','-I','-S','-B']


def need(condition,message):
    if not condition:raise ValueError(message)


def run(*args,timeout=180):
    return subprocess.check_output(args,timeout=timeout,stderr=subprocess.STDOUT)


def units(commit):return [f'kit-pos-{role}@{commit}.service' for role in ROLES]


def active(unit):return run('systemctl','show',unit,'-p','ActiveState','--value').strip().decode()


def probe(path):
    raw=run('curl','--noproxy','*','-sS','--http1.1','--max-time','8','--resolve','pos.kit.africa:443:127.0.0.1','-D','-','https://pos.kit.africa'+path)
    head,body=raw.split(b'\r\n\r\n',1)
    lines=head.decode('latin1').splitlines()
    return int(lines[0].split()[1]),dict((key.lower(),value.strip()) for key,value in [row.split(':',1) for row in lines[1:]]),body


def check_http(commit,feed):
    status,headers,body=probe('/api/health')
    need(status==200 and headers.get('x-kit-release')==commit and json.loads(body)=={'ok':True,'hub':False,'service':'kit-server'},'Public route did not serve expected release')
    status,_,body=probe('/pos-desktop/updates/latest.yml')
    need(status==200 and body==feed,'Desktop update feed changed')
    build=Path('/opt/apps/kit-direct-releases')/('v8-'+commit)/'public/build'
    manifest=(build/'manifest.json').read_bytes()
    status,_,body=probe('/build/manifest.json')
    need(status==200 and body==manifest,'Public frontend manifest differs')
    chunk=json.loads(manifest)['resources/js/Pages/Rentals/Units/UnitDrawer.vue']['file']
    need(re.fullmatch(r'assets/UnitDrawer-[\w-]+\.js',chunk),'Unexpected unit drawer chunk')
    status,_,body=probe('/build/'+chunk)
    need(status==200 and body==(build/chunk).read_bytes(),'Public unit drawer asset differs')
    conn=HTTPConnection('127.0.0.1',8098,timeout=6)
    try:
        conn.request('GET','/internal/server-scripts/gateway',headers={'Host':'localhost'})
        reply=conn.getresponse()
        need(reply.status==403 and reply.getheader('X-Kit-Release')==commit,'Gateway identity or authorization changed')
    finally:conn.close()


def switch():
    need(not DIR.exists(),'Handoff already attempted; inspect its outcome before further action')
    stage=runpy.run_path(str(CTRL/'stage-private.py'))
    route_file=PRIOR/'route-operator.4e391a3/guarded-route-change.py'
    need(stage['sha'](route_file)=='bbf5e41d9d74e178ea312a3db46f852971bb7367a541633127ff9846d1de9a15','Route operator differs')
    router=runpy.run_path(str(route_file))
    private=CTRL/'private-readiness'
    candidate=json.loads((private/'candidate-spec.json').read_bytes())
    receipt=json.loads((private/'candidate-proof.json').read_bytes())
    need(receipt['status']=='candidate_only' and receipt['mode']=='candidate' and candidate['release']['commit']==NEW,'Private candidate proof required')
    need(run('git','-C',CTRL/'validated-source','rev-parse','HEAD^').decode().strip()==OLD,'Expected a direct child of the live release')
    paths=set(run('git','-C',CTRL/'validated-source','diff','--name-only',OLD,NEW).decode().splitlines())
    need(paths=={'Modules/Rentals/Http/Controllers/App/UnitsController.php','Modules/Rentals/Services/Engine/UnitWriter.php','resources/js/Pages/Rentals/Units/UnitDrawer.vue','tests/Feature/Rentals/App/UnitsPageTest.php','tests/Frontend/kit-rentals-units.test.mjs'},'No-DDL rollback contract does not apply')
    old,new=units(OLD),units(NEW)
    need(all(active(unit)=='active' for unit in old) and all(active(unit)=='inactive' for unit in new),'Unexpected starting consumers')
    need(all(active(f'kit-pos-fpm@{commit}.service')=='active' for commit in (OLD,NEW)),'Both FPM pools must be available')
    status,_,feed=probe('/pos-desktop/updates/latest.yml');need(status==200 and b'version: 3.6.6' in feed,'Unexpected desktop feed')
    check_http(OLD,feed)
    retained=next(PRIOR.glob('native-candidate-audit.*/deployed-spec-prepared.json'))
    spec=json.loads(retained.read_bytes())
    tool=CTRL/'validated-source/deploy/production/kit-v8-native-runtime.py'
    changes=[]
    sources=('candidate-main.conf','candidate-internal-gateway.conf','candidate-voice-wrapper.sh')
    for path,name in zip(router['TARGETS'],sources,strict=True):
        path=Path(path); router['protected'](path)
        before=(PRIOR/'release-preparation'/name).read_bytes()
        need(path.read_bytes()==before,'Active route/wrapper drift: '+name)
        changes.append((path,before,stage['rewrite'](before.decode()).encode()))
    DIR.mkdir(mode=0o700)
    anticipated=DIR/'candidate-main.conf'
    stage['write'](anticipated,changes[0][2],0o400)
    runtime=runpy.run_path(str(tool))
    runtime['nginx_identity'](dict(spec['nginx'],config=str(anticipated),fpm_endpoint=candidate['nginx']['fpm_endpoint']),{'release_dir':candidate['release']['dir'],'commit':NEW})
    syntax=lambda:run('/usr/sbin/nginx','-t')
    reload=lambda:run('systemctl','reload','nginx')
    def transition(rows):router['transition'](rows,Path.read_bytes,router['replace'],syntax,reload)
    old_audit=json.loads(run(*PY,tool,'audit','--spec',retained,timeout=480))
    need(old_audit['status']=='verified' and old_audit['mode']=='deployed','Current production audit failed')
    spec['release']=candidate['release'];spec['runtime']=candidate['runtime'];spec['nginx']['fpm_endpoint']=candidate['nginx']['fpm_endpoint']
    for row in spec['services']:
        if row['role']=='reverb':continue
        row.update(json.loads(stage['rewrite'](json.dumps(row))))
        for file in row['config_sha256']:row['config_sha256'][file]=stage['sha'](Path(file))
    deployed=DIR/'deployed-spec.json'
    stage['write'](deployed,json.dumps(spec,sort_keys=True).encode(),0o400)
    routed=False
    try:
        run('systemctl','stop',old[0],timeout=180)
        run('systemctl','stop',*old[1:],timeout=1900)
        need(all(active(unit)=='inactive' for unit in old),'Old consumers not drained')
        run('systemctl','start',*new[1:]); transition(changes);routed=True
        for attempt in range(8):
            try:check_http(NEW,feed);break
            except (ValueError,OSError,subprocess.SubprocessError):
                if attempt==7:raise
                time.sleep(1)
        run('systemctl','start',new[0]);need(all(active(unit)=='active' for unit in new),'New consumers not active')
        result=run(*PY,tool,'audit','--spec',deployed,timeout=480)
        need(json.loads(result)['mode']=='deployed' and json.loads(result)['status']=='verified','Missing deployed audit')
        run('systemctl','enable',f'kit-pos-fpm@{NEW}.service',*new)
        run('systemctl','disable',*old)
        check_http(NEW,feed)
        stage['write'](DIR/'deployed-audit.json',result,0o400)
        print('Verified public hotfix and retained sidecars; prior FPM remains available.')
    except BaseException:
        if routed:transition([(path,after,before) for path,before,after in changes])
        run('systemctl','stop',*new,timeout=1900)
        run('systemctl','start',*old)
        run('systemctl','enable',*old)
        run('systemctl','disable',*new)
        check_http(OLD,feed)
        print('Restored and verified the previous production release.',flush=True)
        raise


if __name__=='__main__':
    need(os.geteuid()==0 and sys.flags.isolated and sys.flags.no_site,'Require isolated root operator')
    os.umask(0o077)
    with open('/run/lock/kit-v8-production-release.lock','a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        switch()
