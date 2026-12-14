import json
import os
from pathlib import Path
import pwd
import runpy
import statistics
import subprocess
import tempfile
import threading
import time

repo=Path(__file__).resolve().parent
module=runpy.run_path(str(repo/'station-online-column.py'))
with tempfile.TemporaryDirectory(prefix='station-ledger-qa-') as tmp:
    root=Path(tmp)
    root.chmod(0o755)
    settings=root/'fixture.cnf'
    settings.write_text('[client]\nhost=database\nuser=root\npassword=disposable-station-schema-fixture\nport=3306\n')
    settings.chmod(0o600)
    owner=pwd.getpwnam('www-data')
    os.chown(settings,owner.pw_uid,owner.pw_gid)
    db='station_qa'
    def sql(statement,database=None):
        names=[] if database is None else [database]
        return subprocess.check_output(['mariadb','--defaults-file='+str(settings),'--skip-ssl','-BN',*names,'-e',statement],text=True).strip()
    assert sql('SELECT @@hostname') and sql('SELECT VERSION()').startswith('10.11.')
    sql('CREATE DATABASE '+db)
    sql("CREATE USER 'station_fixture'@'%' IDENTIFIED BY 'ephemeral-online-migration'")
    sql("GRANT ALL PRIVILEGES ON station_qa.* TO 'station_fixture'@'%'")
    dba_stamp=sql('SELECT @@hostname,@@port,@@version,@@server_id')
    replica_rows=sql('SHOW ALL SLAVES STATUS')
    attached=sql('SHOW SLAVE HOSTS')
    senders=int(sql("SELECT COUNT(*) FROM information_schema.processlist WHERE command LIKE 'Binlog Dump%'"))
    # This is the same database-scoped grant as the Standard service account.
    settings.write_text('[client]\nhost=database\nuser=station_fixture\npassword=ephemeral-online-migration\nport=3306\n')
    topology=dict(same_server=sql('SELECT @@hostname,@@port,@@version,@@server_id')==dba_stamp,source_channels=len(replica_rows.splitlines()),attached_replicas=len(attached.splitlines()),binlog_senders=senders)
    sql('CREATE TABLE transactions(id INT UNSIGNED PRIMARY KEY) ENGINE=InnoDB',db)
    sql('INSERT INTO transactions SELECT seq FROM seq_1_to_100001',db)
    sql('CREATE TABLE pos_kot_line_progress(transaction_id INT UNSIGNED NOT NULL, line_key VARCHAR(191) NOT NULL, printed_qty DECIMAL(22,6) NULL, PRIMARY KEY(transaction_id,line_key), CONSTRAINT progress_tx FOREIGN KEY(transaction_id) REFERENCES transactions(id) ON DELETE CASCADE) ENGINE=InnoDB',db)
    sql("INSERT INTO pos_kot_line_progress SELECT 1+FLOOR((seq-1)/4),UUID(),CASE WHEN MOD(seq,10)=0 THEN NULL ELSE seq/1000000 END FROM seq_1_to_360000",db)
    sql("INSERT INTO pos_kot_line_progress VALUES(100001,'cashier',0)",db)
    def balance():
        return sql("SELECT COUNT(*),COUNT(printed_qty),CAST(SUM(printed_qty) AS DECIMAL(30,9)) FROM pos_kot_line_progress WHERE transaction_id<>100001",db)
    before=balance()
    assert before.split()[0]=='360000'
    tools=module['unpack_online_tools'](root)
    stop=threading.Event()
    times=[]
    failed=[]
    def till():
        while not stop.is_set():
            start=time.monotonic()
            try:sql("UPDATE pos_kot_line_progress SET printed_qty=printed_qty+1 WHERE transaction_id=100001 AND line_key='cashier'",db)
            except Exception as e:failed.append(type(e).__name__);return
            times.append(time.monotonic()-start)
            stop.wait(0.05)
    writer=threading.Thread(target=till)
    writer.start()
    try: result=module['widen_online'](tools,settings,db,topology)
    finally:stop.set();writer.join(timeout=5)
    assert not failed and len(times)>=2 and max(times)<2.5,times
    assert before==balance()
    assert int(sql("SELECT CAST(printed_qty AS SIGNED) FROM pos_kot_line_progress WHERE transaction_id=100001",db))==len(times)
    sql("UPDATE pos_kot_line_progress SET printed_qty=0.123456789 WHERE transaction_id=100001",db)
    assert sql("SELECT printed_qty FROM pos_kot_line_progress WHERE transaction_id=100001",db)=='0.123456789'
    assert sql("SELECT COUNT(*) FROM information_schema.triggers WHERE trigger_schema=DATABASE()",db)=='0'
    fk="SELECT COUNT(*) FROM information_schema.key_column_usage WHERE table_schema=DATABASE() AND table_name='pos_kot_line_progress' AND column_name='transaction_id' AND referenced_table_name='transactions' AND referenced_column_name='id'"
    assert sql(fk,db)=='1'
    sql('DELETE FROM transactions WHERE id=100001',db)
    assert sql("SELECT COUNT(*) FROM pos_kot_line_progress WHERE transaction_id=100001",db)=='0'
    # Laravel issues this same final type once more when recording its normal migration.
    t=time.monotonic()
    sql("ALTER TABLE pos_kot_line_progress MODIFY printed_qty DECIMAL(25,9) NULL",db)
    metadata=time.monotonic()-t
    assert metadata<2.5
    print(json.dumps(dict(immutable_rows=360000,nine_places=True,cashier_writes=len(times),maximum_write_ms=round(max(times)*1000),
          median_write_ms=round(statistics.median(times)*1000),cascade=True,triggers_remaining=0,metadata_ms=round(metadata*1000),online=result),indent=2))
