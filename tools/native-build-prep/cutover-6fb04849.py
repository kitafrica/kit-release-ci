"""One-shot direct POS handoff for the pinned November 19, 2026 production release."""
import hashlib
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time


NEW = '6fb048499bc4112c5f86fbb929ba4f2c7c2630e4'
OLD = 'cb6053893f24d695c00c31cc22231601e708f0df'
CTRL = Path('/root/kit-native-control-' + NEW)
PREP = CTRL / 'release-preparation'
RELEASE = Path('/opt/apps/kit-direct-releases/v8-' + NEW)
RETAINED = RELEASE.with_name('v8-' + OLD)
PHP = '/usr/lib/kit-native-php84-8.4.23-20260922/bin/php8.4'
PY = ['/usr/bin/python3', '-I', '-S', '-B']
ROLES = ('scheduler', 'worker', 'push-worker', 'mobile-store')
SOURCE_SPEC = '/root/kit-native-control-eb266ba73dacfa2a6dc41851fbec1673badd3fe0/retained-spec.json'
HASH = 'd24c1edf563353c71dfddcb47b3c57a8c5386f24c4b093fdbe8f61929f91c7c5'
ROUTER = CTRL / 'route-operator.4e391a3/guarded-route-change.py'
WORK = None


def need(condition, message):
    if not condition:
        raise RuntimeError(message)


def call(args, *, timeout=45, data=None, keep_lock=False):
    result = subprocess.run(args, input=data, capture_output=True, timeout=timeout,
                            pass_fds=(9,) if keep_lock else ())
    if result.returncode:
        if WORK:
            with tempfile.NamedTemporaryFile(dir=WORK, prefix='failed-command-', delete=False) as log:
                log.write(result.stdout + result.stderr)
        raise RuntimeError(f'{Path(args[0]).name} exited {result.returncode}; diagnostics kept privately')
    return result.stdout


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write(path, data, mode=0o400):
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY, mode), 'wb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def event(name):
    print(time.strftime('%FT%TZ', time.gmtime()), name, flush=True)


def state(unit, prop='ActiveState'):
    return call(['systemctl', 'show', unit, '-p', prop, '--value']).decode().strip()


def unit(role, sha):
    return f'kit-pos-{role}@{sha}.service'


def sql(command, schema='kit'):
    shell = ('set -e;set +x;set -a;. /opt/stack/.env;set +a;export MYSQL_PWD="$MYSQL_ROOT_PASSWORD";'
             'unset MYSQL_ROOT_PASSWORD APP_DB_PASSWORD;exec docker exec -i -e MYSQL_PWD stack-db-1 '
             'mariadb -uroot --batch --raw --skip-column-names --default-character-set=utf8mb4 "$1"')
    return call(['bash', '-c', shell, 'cutover', schema], data=command.encode()).decode().strip()


def one(pattern):
    matches = list(CTRL.glob(pattern))
    need(len(matches) == 1, 'Expected one protected record: ' + pattern)
    return matches[0]


def until(check, seconds, reason):
    end = time.monotonic() + seconds
    while not check():
        if time.monotonic() >= end:
            raise RuntimeError(reason)
        time.sleep(.3)


def route(before, after, restore=False):
    call([*PY, str(ROUTER), '--candidate', NEW, '--manifest-sha256', HASH, '--before', before,
          '--after', after, *(['--restore-before-ddl'] if restore else [])], keep_lock=True)


def http(path, internal=False):
    if internal:
        conn = HTTPConnection('127.0.0.1', 8098, timeout=5)
        try:
            conn.request('GET', path, headers={'Host': 'localhost'})
            response = conn.getresponse()
            return response.status, dict((k.lower(), v) for k, v in response.getheaders()), response.read(65536)
        finally:
            conn.close()
    raw = call(['curl', '--http1.1', '-sS', '--max-time', '6', '--resolve', 'pos.kit.africa:443:127.0.0.1',
                '-D', '-', 'https://pos.kit.africa' + path])
    headers, body = raw.split(b'\r\n\r\n', 1)
    lines = headers.decode('latin1').splitlines()
    return int(lines[0].split()[1]), dict((k.lower(), v.strip()) for k,v in
            (line.split(':', 1) for line in lines[1:])), body


def health(sha):
    status, headers, body = http('/api/health')
    return status == 200 and headers.get('x-kit-release') == sha and json.loads(body) == {
        'ok': True, 'hub': False, 'service': 'kit-server'}


def snapshot(db_schema, tables):
    result = {}
    for table in tables:
        need(re.fullmatch('[a-z_]+', table), 'Unexpected table')
        found = sql("SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='"+table+"';", db_schema)
        if found == '0':
            result[table] = None
        else:
            statement = sql('SHOW CREATE TABLE '+table+';', db_schema).split('\t', 1)[1].strip()
            result[table] = digest(re.sub(r'(?<= )AUTO_INCREMENT=[0-9]+ ', '', statement).encode())
    return result


def pid_children(pid):
    try:
        return {int(n) for n in Path(f'/proc/{pid}/task/{pid}/children').read_text().split()}
    except FileNotFoundError:
        return set()


def idle_fpm(pid):
    children = pid_children(pid)
    try:
        return bool(children) and all(Path(f'/proc/{child}/wchan').read_text().strip() == 'inet_csk_accept'
                                      for child in children)
    except FileNotFoundError:
        return False


def verify_old_cli_absent():
    for proc in Path('/proc').iterdir():
        if not proc.name.isdigit():
            continue
        try:
            if Path(os.readlink(proc/'cwd')) != RETAINED:
                continue
            group = (proc/'cgroup').read_text().strip().rsplit('/',1)[-1]
            if group == unit('fpm', OLD):
                continue
            args = (proc/'cmdline').read_bytes().split(b'\0')
            need(re.fullmatch(r'kit-ai-worker@[1-4]\.service', group) and b'artisan' in args and
                 args[args.index(b'artisan')+1] in (b'kit-ai:job-claim', b'manager-chat:claim'),
                 'Unaccounted retained CLI producer remains')
        except (FileNotFoundError, ProcessLookupError):
            continue


def run():
    import fcntl
    global WORK
    need(sys.platform=='linux' and os.geteuid()==0 and sys.flags.isolated and sys.flags.no_site
         and sys.dont_write_bytecode, 'Use root Python -I -S -B')
    need(os.path.samestat(os.fstat(9), Path('/run/lock/kit-v8-production-release.lock').stat()), 'Wrong release lock')
    fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
    backup_lock = open('/var/lock/kit-db-backup.lock', 'a')
    fcntl.flock(backup_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    WORK = Path(tempfile.mkdtemp(prefix='live-handoff-', dir=CTRL))
    event('starting locked handoff '+WORK.name)
    need(not os.path.lexists(CTRL/'live-ddl-started') and not os.path.lexists(CTRL/'live-schema-verified.json'),
         'This is a one-shot operation; inspect earlier DDL before recovery')
    need(digest(ROUTER.read_bytes())=='bbf5e41d9d74e178ea312a3db46f852971bb7367a541633127ff9846d1de9a15' and
         digest((PREP/'preparation-manifest.json').read_bytes())==HASH, 'Operator pins differ')
    prep=json.loads((PREP/'preparation-manifest.json').read_bytes())
    for name,pin in prep['files'].items():
        need(Path(name).name==name and digest((PREP/name).read_bytes())==pin, 'Prepared file differs')
    need(one('prod-config-warm-probes.*/result.json') and
         json.loads(one('native-candidate-audit.*/candidate-proof.json').read_bytes())['status']=='candidate_only'
         and json.loads(one('production-platform-check.*/result.json').read_bytes())['verified'] and
         json.loads(one('pos-only-precutover-*/bounded-ledger-restore.json').read_bytes())['changed_or_missing_rows']==0,
         'Readiness/backup proofs incomplete')
    runtime = str(CTRL/'validated-source/deploy/production/kit-v8-native-runtime.py')
    retained = call([*PY,runtime,'audit','--spec',SOURCE_SPEC],timeout=300)
    write(WORK/'retained-audit.json',retained)
    proof=json.loads(retained); initial=json.loads(one('retained-observation-*/record.json').read_bytes())
    need(proof['retained_reverb']==initial['retained_reverb'] and
         [s for s in proof['services'] if s['role']=='reverb']==[s for s in initial['services'] if s['role']=='reverb'],
         'Retained Reverb generation changed')
    need(health(OLD), 'Public retained health differs')
    status,_,feed=http('/pos-desktop/updates/latest.yml');need(status==200 and re.search(rb'(?m)^version:\s*3\.6\.6\s*$',feed),'Feed changed')
    public_feed=digest(feed)
    before=json.loads((CTRL/'migration-schema-comparison-before.json').read_bytes())
    baselines=before['kit']['schema_hashes']; expected=before['kitrehearsal6fb04849']['schema_hashes']
    need(snapshot('kit', baselines)==baselines and snapshot('kitrehearsal6fb04849',expected)==expected,'Schema drift before fence')
    migrations=json.loads((PREP/'migration-source-manifest.json').read_bytes())['migrations'];need(len(migrations)==9,'Wrong migration count')
    names=[r['migration'] for r in migrations];need(all(re.fullmatch('[a-z0-9_]+',n) for n in names),'Invalid ledger identifier')
    ledger_sql='SELECT migration FROM migrations WHERE migration IN ('+','.join("'"+n+"'" for n in names)+') ORDER BY migration;'
    need(not sql(ledger_sql),'Nonempty candidate ledger')
    for row in migrations:
        path=RELEASE/row['path'];need(path.resolve(strict=True)==path and digest(path.read_bytes())==row['sha256'],'Migration source differs')
    scratch=Path(tempfile.mkdtemp(prefix='kit-reviewed-migrations-',dir='/var/tmp'));os.chown(scratch,0,33);os.chmod(scratch,0o750)
    for name in ('run-one-reviewed-migration.php','migration-source-manifest.json'):
        path=scratch/name;write(path,(PREP/name).read_bytes());os.chown(path,0,33);os.chmod(path,0o440)
    old=[unit(role,OLD) for role in ROLES];new=[unit(role,NEW) for role in ROLES];groups={u:Path('/sys/fs/cgroup'+state(u,'ControlGroup')) for u in old}
    for u in old:
        need(state(u)=='active' and state(u,'UnitFileState')=='enabled' and not state(u,'DropInPaths'),'Retained service drift')
    for u in new:need(state(u)=='inactive' and state(u,'UnitFileState')=='disabled','Unexpected candidate producer')
    master=int(state('nginx.service','MainPID'));fpm=int(state(unit('fpm',OLD),'MainPID'));drops=[];fenced=stopping=exposed=False
    need(all(group.is_relative_to('/sys/fs/cgroup/system.slice') and group.name==u and (group/'cgroup.procs').is_file()
             for u,group in groups.items()),'Retained cgroup identity differs')
    try:
        for u in old:
            folder=Path('/run/systemd/system')/(u+'.d');folder.mkdir(mode=0o755,exist_ok=True)
            drop=folder/'97-kit-cutover-safe-drain.conf';write(drop,b'[Service]\nKillMode=mixed\nKillSignal=SIGTERM\nSendSIGKILL=no\nTimeoutStopSec=infinity\n',0o644);drops.append(drop)
        call(['systemctl','daemon-reload'])
        for u in old:
            need([state(u,p) for p in ('KillMode','KillSignal','SendSIGKILL','TimeoutStopUSec')]==['mixed','15','no','infinity'],'Drain policy not effective')
        nginx_children=pid_children(master);need(bool(nginx_children),'No retained Nginx children')
        event('installing scoped HTTP and gateway hold');route('retained','fence');fenced=True
        for path,internal in [('/mobile-app/v1/apartment',False),('/internal/server-scripts/gateway',True)]:
            until(lambda: (lambda r:r[0]==503 and r[1].get('retry-after')=='60')(http(path,internal)),12,'Fence not effective')
        need(health(OLD) and digest(http('/pos-desktop/updates/latest.yml')[2])==public_feed,'Ordinary POS or feed interrupted')
        stopping=True;call(['systemctl','stop','--no-block',*old]);event('waiting for old workers and requests to finish')
        until(lambda:all(state(u)=='inactive' and not any(f.read_text().strip() for f in groups[u].glob('**/cgroup.procs')) for u in old),1980,'Worker drain incomplete')
        until(lambda:not nginx_children.intersection(pid_children(master)),45,'Pre-fence Nginx connections are still draining')
        until(lambda:idle_fpm(fpm),30,'Old PHP requests are not idle');verify_old_cli_absent()
        counts=sql("SELECT (SELECT COUNT(*) FROM wallet_security_states WHERE new_device_until>CURRENT_TIMESTAMP),(SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE STATE LIKE '%metadata lock%'),(SELECT COUNT(*) FROM information_schema.INNODB_TRX WHERE TIMESTAMPDIFF(SECOND,trx_started,NOW())>10);")
        need(counts=='0\t0\t0' and not sql(ledger_sql) and snapshot('kit',baselines)==baselines,'Fenced schema, pauses or DB lock check refused')
        call(['systemctl','disable',*old]);need(all(state(u,'UnitFileState')=='disabled' for u in old),'Retained producers still enabled')
        event('fenced zero-pause and lock checks passed; executing nine reviewed migrations')
        write(CTRL/'live-ddl-started',str(WORK).encode());
        for row in migrations:
            raw=call(['runuser','-u','www-data','--','env','-i','HOME=/nonexistent','MIBS=','APP_ENV=production','PATH=/usr/bin:/bin',PHP,str(scratch/'run-one-reviewed-migration.php'),str(RELEASE),row['path']],timeout=165)
            write(WORK/(row['migration']+'.log'),raw);record=json.loads(raw.strip().splitlines()[-1]);need(record['migration']==row['migration'] and record['exit_code']==0,'Migration did not complete');event('migration '+str(row['order'])+' passed')
        need(sql(ledger_sql).splitlines()==sorted(names) and snapshot('kit',expected)==expected,'Live schema or ledger differs from rehearsal')
        write(CTRL/'live-schema-verified.json',json.dumps({'candidate':NEW,'reviewed_migrations':9,'matches_rehearsal':True,'transactions_unchanged':expected['transactions']==baselines['transactions']}).encode())
        call(['systemctl','start',*new[1:]]);need(all(state(u)=='active' for u in new[1:]) and state(new[0])=='inactive','Candidate worker handoff incomplete')
        event('promoting candidate routes and voice');route('fence','candidate');exposed=True
        until(lambda:health(NEW),15,'Public release did not switch')
        status,headers,_=http('/internal/server-scripts/gateway',True);need(status==403 and headers.get('x-kit-release')==NEW,'Gateway guard or identity differs')
        need(http('/pos-desktop/updates/latest.yml')[0]==200 and digest(http('/pos-desktop/updates/latest.yml')[2])==public_feed,'Desktop feed drifted')
        call(['systemctl','start',new[0]]);call(['systemctl','enable',unit('fpm',NEW),*new])
        need(all(state(u)=='active' for u in new) and all(state(u)=='inactive' for u in old),'Background authority differs')
        event('candidate owns public traffic and scheduler; verifying deployed runtime')
        raw=call([*PY,runtime,'audit','--spec',str(one('native-candidate-audit.*/deployed-spec-prepared.json'))],timeout=300)
        write(WORK/'deployed-audit.json',raw);need(json.loads(raw)['mode']=='deployed','Invalid deployed audit');event('deployed audit passed')
    except BaseException:
        if not os.path.lexists(CTRL/'live-ddl-started'):
            if stopping:
                call(['systemctl','enable',*old]);call(['systemctl','start',*old],timeout=2100)
            if fenced:route('fence','retained',True)
            event('pre-DDL failure; retained authority preserved')
        elif exposed:
            event('post-DDL failure; preserving schema and holding security routes')
            route('candidate','emergency')
        else:event('post-DDL failure; preserving schema and scoped security hold')
        raise
    finally:
        for drop in drops:
            if drop.exists():drop.unlink()
        if drops:call(['systemctl','daemon-reload'])
        for name in ('run-one-reviewed-migration.php','migration-source-manifest.json'):(scratch/name).unlink()
        scratch.rmdir()


def matches_index_declaration_order(live, rehearsed):
    pending = '  KEY `mobile_external_identity_pending_index` (`user_id`,`pending_until`),'
    foreign = '  KEY `mobile_app_external_identities_user_id_foreign` (`user_id`),'
    pair = pending + '\n' + foreign
    return live.count(pair) == 1 and live.replace(pair, foreign + '\n' + pending, 1) == rehearsed


def finish_reviewed_ddl():
    import fcntl
    import importlib.util
    global WORK
    need(os.geteuid()==0 and sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode,'Use isolated root Python')
    need(os.path.samestat(os.fstat(9),Path('/run/lock/kit-v8-production-release.lock').stat()),'Wrong lock')
    fcntl.flock(9,fcntl.LOCK_EX|fcntl.LOCK_NB)
    WORK=Path(tempfile.mkdtemp(prefix='finish-live-handoff-',dir=CTRL))
    marker=Path((CTRL/'live-ddl-started').read_text());need(marker==CTRL/'live-handoff-ueh_bbm5','Unexpected original handoff')
    need(digest((PREP/'preparation-manifest.json').read_bytes())==HASH and digest(ROUTER.read_bytes())=='bbf5e41d9d74e178ea312a3db46f852971bb7367a541633127ff9846d1de9a15','Route controls changed')
    pins=json.loads((PREP/'preparation-manifest.json').read_bytes())['files']
    for name,pin in pins.items():need(Path(name).name==name and digest((PREP/name).read_bytes())==pin,'Preparation changed')
    for active,prepared in [('/etc/nginx/conf.d/09-kit-v8-green-pos.conf','migration-main.conf'),('/etc/nginx/conf.d/09-kit-v8-server-scripts-internal.v8-e439689a.conf','hold-internal-gateway.conf'),('/usr/local/libexec/kit-ai-voice-artisan','retained-voice-wrapper.sh')]:
        need(digest(Path(active).read_bytes())==pins[prepared],'Live route not in reviewed migration hold')
    for path,internal in [('/mobile-app/v1/apartment',False),('/internal/server-scripts/gateway',True)]:
        status,headers,_=http(path,internal);need(status==503 and headers.get('retry-after')=='60','Security hold differs')
    need(health(OLD),'Ordinary POS not healthy');status,_,feed=http('/pos-desktop/updates/latest.yml');need(status==200 and re.search(rb'(?m)^version:\s*3\.6\.6\s*$',feed),'Desktop feed differs')
    old=[unit(role,OLD) for role in ROLES];new=[unit(role,NEW) for role in ROLES]
    need(all(state(u)=='inactive' and state(u,'UnitFileState')=='disabled' for u in old+new),'Unexpected producer authority')
    verify_old_cli_absent()
    migrations=json.loads((PREP/'migration-source-manifest.json').read_bytes())['migrations'];names=[r['migration'] for r in migrations]
    need(len(names)==len(set(names))==9 and all(re.fullmatch('[a-z0-9_]+',n) for n in names),'Invalid manifest')
    for row in migrations:
        log=json.loads((marker/(row['migration']+'.log')).read_bytes().strip().splitlines()[-1]);need(log['candidate_commit']==NEW and log['exit_code']==0 and log['migration']==row['migration'],'Missing migration execution receipt')
    ledger=sql('SELECT migration FROM migrations WHERE migration IN ('+','.join("'"+n+"'" for n in names)+') ORDER BY migration;')
    need(ledger.splitlines()==sorted(names),'Ledger mismatch')
    fixture='kitrehearsal6fb04849';before=json.loads((CTRL/'migration-schema-comparison-before.json').read_bytes());expected=before[fixture]['schema_hashes'];actual=snapshot('kit',expected);different={n for n in expected if expected[n]!=actual[n]};table='mobile_app_external_identities'
    need(different=={table} and expected['transactions']==before['kit']['schema_hashes']['transactions'],'Unexpected schema differences')
    def create(database):return re.sub(r'(?<= )AUTO_INCREMENT=[0-9]+ ','',sql('SHOW CREATE TABLE '+table+';',database).split('\t',1)[1].strip())
    sql_live,sql_rehearsed=create('kit'),create(fixture)
    need(digest(sql_rehearsed.encode())==expected[table] and digest(sql_live.encode())==actual[table] and matches_index_declaration_order(sql_live,sql_rehearsed),'Not the exact two adjacent index declarations')
    deployed=one('native-candidate-audit.*/deployed-spec-prepared.json');spec=json.loads(deployed.read_bytes());tool=CTRL/'validated-source/deploy/production/kit-v8-native-runtime.py';loader=importlib.util.spec_from_file_location('release_runtime',tool);runtime=importlib.util.module_from_spec(loader);loader.loader.exec_module(runtime)
    runtime.nginx_identity(dict(spec['nginx'],config=str(PREP/'candidate-main.conf')),{'release_dir':str(RELEASE),'commit':NEW})
    write(CTRL/'live-schema-verified.json',json.dumps({'candidate':NEW,'reviewed_migrations':9,'matches_rehearsal':True,'transactions_unchanged':True,'index_declaration_order_only':table,'actual':actual,'rehearsal':expected}).encode());event('nine live migrations and complete schema verified; no DDL replayed')
    exposed=False
    try:
        call(['systemctl','start',*new[1:]]);need(all(state(u)=='active' for u in new[1:]) and state(new[0])=='inactive','Worker handoff refused')
        route('fence','candidate');exposed=True;until(lambda:health(NEW),15,'Public identity did not switch');event('public main release verified '+NEW)
        status,headers,_=http('/internal/server-scripts/gateway',True);need(status==403 and headers.get('x-kit-release')==NEW,'Gateway guard differs')
        status,_,body=http('/pos-desktop/updates/latest.yml');need(status==200 and digest(body)==digest(feed),'Feed changed')
        call(['systemctl','start',new[0]]);call(['systemctl','enable',unit('fpm',NEW),*new]);need(all(state(u)=='active' for u in new) and all(state(u)=='inactive' for u in old),'Consumer handoff differs');event('new scheduler active and old consumers inactive')
        record=call([*PY,str(tool),'audit','--spec',str(deployed)],timeout=360);need(json.loads(record)['mode']=='deployed','Deployed audit missing');write(WORK/'deployed-audit.json',record);event('deployed audit passed')
    except BaseException:
        if exposed:route('candidate','emergency');event('post-DDL scoped recovery active')
        raise


if __name__=='__main__':
    if sys.argv[1:]==['--finish-verified-ddl']:finish_reviewed_ddl()
    elif len(sys.argv)==1:run()
    else:raise SystemExit('Unknown operation')
