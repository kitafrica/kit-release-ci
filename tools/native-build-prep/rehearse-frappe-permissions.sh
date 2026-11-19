#!/bin/bash
set -euo pipefail
base=/var/lib/kit-ent-rehearsal-pma-70ca59a3
bench=/home/frappe/frappe-bench
source=/home/frappe/releases/kit-pos/70ca59a3e248da00a9dc62960600f6f42f2089db
site=kit-rehearsal.invalid
fixture=$base/fs
apps=(frappe erpnext hrms offsite_backups saleslive kit_pos rental_pms ddamu_customizations)
case ${1:-pma} in
    pma) ;;
    ddamu) site=ddamu-rehearsal.invalid; fixture=$base/fs-ddamu; apps+=(kit_pos_efris_integration) ;;
    *) exit 2 ;;
esac
phase=${2:-catalogue}
case $phase in catalogue|upgrade) ;; *) exit 2 ;; esac
dbpid=$(systemctl show kit-ent-lab-pma-db -p MainPID --value)
test "$dbpid" -gt 1
test "$base/data" -ef "/proc/$dbpid/root/var/lib/mysql"
test "$base/socket/kit-rehearsal.sock" -ef "/proc/$dbpid/root/run/mysqld/kit-rehearsal.sock"
test -S "$base/fs/cache/redis.sock"
test -d "$fixture/sites/$site"
test ! -e "$fixture/sites/multax.kit.africa"
cd "$base"
printf '%s\n' "${apps[@]}" > "$fixture/sites/apps.txt"
mounts=()
install -d -m 0755 "$base/jail"
for entry in bin sbin lib lib64; do
    if ! test -L "$base/jail/$entry"; then ln -s "usr/$entry" "$base/jail/$entry"; fi
    test "$(readlink "$base/jail/$entry")" = "usr/$entry"
done
for app in "${apps[@]}"; do
    package="$bench/apps/$app/$app"
    if [[ "$app" == kit_pos ]]; then package="$source/kit_pos"; fi
    mounts+=(-p "BindReadOnlyPaths=$package:$bench/apps/$app/$app")
done
exec systemd-run --pipe --wait --collect -p User=frappe -p Group=frappe -p "RootDirectory=$base/jail" \
    -p PrivateNetwork=yes -p PrivateDevices=yes -p PrivateTmp=yes -p ProtectProc=invisible -p ProcSubset=pid \
    -p NoNewPrivileges=yes -p CapabilityBoundingSet= -p MemoryMax=320M -p CPUQuota=50% -p Nice=10 \
    -p 'BindReadOnlyPaths=/usr /etc/passwd /etc/group' -p "BindReadOnlyPaths=$bench/env" "${mounts[@]}" \
    -p "BindPaths=$fixture/sites:$bench/sites $fixture/logs:$bench/logs" \
    -p "BindReadOnlyPaths=$base/socket/kit-rehearsal.sock:/run/rehearsal/db.sock $base/fs/cache:/run/rehearsal/cache" \
    --setenv=HOME=/tmp --setenv=LANG=C.UTF-8 --setenv=PYTHONDONTWRITEBYTECODE=1 \
    -p "WorkingDirectory=$bench/sites" "$bench/env/bin/python" - "$site" "$phase" <<'PY'
import hashlib
import json
import os
import sys
from pathlib import Path

import frappe
import kit_pos

site, phase = sys.argv[1:]
database, role_count, disabled = {'kit-rehearsal.invalid': ('kit_lab_pma', 748, 478),
                                  'ddamu-rehearsal.invalid': ('kit_lab_ddamu', 813, 494)}[site]
assert not Path('/run/mysqld').exists()
assert not Path('multax.kit.africa').exists() and not Path('/var/backups').exists()
assert Path(kit_pos.__file__).resolve() == Path('/home/frappe/frappe-bench/apps/kit_pos/kit_pos/__init__.py')
frappe.init(site=site, sites_path=os.getcwd())
assert frappe.conf.db_socket == '/run/rehearsal/db.sock' and frappe.conf.db_name == database
assert str(frappe.conf.redis_cache).startswith('unix:///run/rehearsal/cache/')
frappe.connect()
assert frappe.db.sql('SELECT DATABASE(), @@skip_networking, @@port')[0] == (database, 1, 0)
frappe.set_user('Administrator')

def role_snapshot():
    rows = frappe.db.sql('SELECT * FROM `tabKit POS Role Permission` ORDER BY BINARY name', as_dict=True)
    digest = hashlib.sha256(json.dumps(rows, default=str, sort_keys=True).encode()).hexdigest()
    return len(rows), sum(row.enabled == 0 for row in rows), digest

before = role_snapshot()
assert before[:2] == (role_count, disabled)
from kit_pos.connector.bootstrap import PERMISSION_DEFINITIONS
from kit_pos.setup.permissions import sync_permission_catalogue
expected = {row['key'] for row in PERMISSION_DEFINITIONS}
patch = 'kit_pos.patches.v2_9.desktop_users_contract'
patches = lambda: set(frappe.get_all('Patch Log', pluck='patch'))
original_patches = patches()
assert patch not in original_patches
assert bool(frappe.db.exists('DocType', 'Kit POS Permission')) == (phase == 'upgrade')
def accounting_checksums():
    tables = ['__Auth', 'tabUser Permission', 'tabStock Ledger Entry', 'tabBin', 'tabGL Entry', 'tabStock Entry']
    checks = frappe.db.sql('CHECKSUM TABLE ' + ','.join('`' + name + '`' for name in tables))
    assert len(checks) == len(tables) and all(isinstance(value, int) for _, value in checks)
    return checks

checksums = accounting_checksums()
for iteration in range(2):
    if phase == 'catalogue':
        frappe.reload_doc('kit_pos', 'doctype', 'kit_pos_permission', force=True)
        sync_permission_catalogue()
    else:
        from frappe.modules.patch_handler import run_single
        from kit_pos.setup.product_receipts import ensure_schema
        for name in ('kit_pos_desktop_user_protocol', 'kit_pos_product_receipt', 'kit_pos_staff'):
            frappe.reload_doc('kit_pos', 'doctype', name, force=True)
        frappe.reload_doc('kit_pos', 'workspace', 'kit_pos_desktop', force=True)
        run_single(patchmodule=patch)
        ensure_schema()
    frappe.db.commit()
    assert set(frappe.get_all('Kit POS Permission', pluck='name')) == expected
    assert role_snapshot() == before
    assert accounting_checksums() == checksums
    assert patches() == (original_patches | {patch} if phase == 'upgrade' else original_patches)
    if phase == 'upgrade':
        assert frappe.db.exists('Kit POS Desktop User Protocol', 'desktop-users-v1')
        assert frappe.db.table_exists('Kit POS Product Receipt')
print(json.dumps({'site': site, 'phase': phase, 'catalogue_entries':len(expected), 'passes':2,
                  'role_rows_preserved':before[0], 'disabled_rows_preserved':before[1]}))
frappe.destroy()
PY
