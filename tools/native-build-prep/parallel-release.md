# Parallel native qualification

`native-laravel-parallel.yml` performs one private input intake, 25 independent
native workers, then a fresh production build. The workers are security,
dependencies, platform, syntax/style, migrations, modules, release tooling,
malware, runtime, and `core-00` through `core-15`. Matrix failures do not cancel
the other workers. GitHub account concurrency limits can queue workers.

Every worker receives the same five pinned input files from this invocation's
private input artifact. Each independently verifies the source commit and tree,
PHP runtime archive and fingerprint, Composer binary, and sealed retained
capture. Signed download URLs exist only in the initial intake job; the later
workers and final build do not depend on those expiring URLs. Delete the five
temporary URL secrets only after intake has successfully uploaded its input
artifact (or after the whole run has stopped).

Each worker retains the native runner's root-owned read-only toolchain,
private checkout, private MariaDB server/socket, offline verification network,
bounded systemd units and accounting observer. Test dependencies are installed
in that worker's own checkout. The existing native limits remain unchanged:
30 minutes for preparation, 120 minutes for verification, and the existing
database/runtime limits. The 180-minute job envelope allows setup and evidence
collection around those limits. Every shard has its own verification envelope;
the former whole-core 120-minute bottleneck is not shared across shards.

Each core worker discovers the entire unfiltered configured PHPUnit suite.
Files use sorted configured inventory position modulo 16. Every selected file
still runs in a fresh PHP process. The existing JUnit identity comparison and
skip/dependency policy remain in force. Each worker preserves the complete
discovery XML, complete inventory, exact executed dataset identities, event
log, source/dependency inventories and native resource receipts.

Aggregation requires all 25 named successful workers from the same run,
attempt and input-manifest hash. It verifies every worker receipt, identical
source/runtime/toolchain/test-dependency bytes, the committed PHPUnit
configuration and file hashes, every unfiltered discovery XML, and the exact
once-only union of configured files and test identities. A worker receipt is
not a complete native gate proof. Missing, duplicate, foreign, narrowed or
failed coverage prevents the aggregate proof and production build.

The final job imports only sealed evidence. The existing production builder
creates its own fresh locked `--no-dev` dependencies and frontend assets after
aggregate validation; it receives no worker checkout or test vendor tree.
The production artifact includes the complete nested worker evidence. All
proofs retain the build-only boundary and require later production re-audit
and candidate readiness. This workflow does not deploy.

## Pin and dispatch

`native-direct-build.yml` is a separate manual, single-VM packaging workflow. Supply the
exact pinned `source_sha`. It can reuse a prior first-attempt input artifact by run ID;
if only the source delta changed, stage only `KIT_LARAVEL_NATIVE_DELTA_URL` and remove
it after the five-file verification step. Its output is `native-direct-*`, never a
qualification proof. It does not change a release pointer, run migrations or route traffic.

If a previous first-attempt intake for the same inputs is retained in this private repository, dispatch with `sealed_input_run` set to that run ID instead of staging URL secrets. Only its five input files may be imported; this intake checks the exact names, sizes and SHA-256 digests against the current pinned manifest before sealing them under the new invocation. No test receipts or build artifacts are imported.

Intake records its hosted image version and the digest of the unmodified dpkg status file. Each worker and the final builder can request up to six fresh hosted VMs to match both values before downloading inputs or provisioning. Only a baseline mismatch triggers another allocation; an exhausted allocation, invalid identity, provisioning error or failed qualification gate fails the run. No provisioned toolchain checks change. If the intake image has left the fleet, start a new invocation rather than mixing evidence across runs.

1. Integrate the reviewed backend native-tool changes into the final clean
   candidate. Push that exact backend commit and obtain its tree hash.
2. Stage that commit using the existing private delta-bundle helper. Update
   `.github/native-laravel-inputs.json` and the explicit final-SHA assertion in
   `ci-run.py` to the same candidate. Preserve the runtime, retained capture,
   Composer and base-bundle pins. A prior focused preflight remains separate
   evidence; the full parallel run performs its own complete discovery.
3. Commit and push the input manifest and explicit source assertion with the
   reviewed parallel workflow/controller. Run `test-parallel-run.py` and
   actionlint before dispatch. Do not repin while another run uses the URL
   secrets or while the same qualification is active.
4. Refresh the five existing private URL secrets with the scoped helper, then
   dispatch **`native-laravel-parallel.yml`** at that exact CI commit/ref. Do not
   use the old `stage-dispatch-final-full.mjs`: it targets the serial workflow
   and assumes an obsolete 78-file focused inventory.
5. Record the workflow run ID, attempt, CI commit, source commit/tree, runtime
   hash and input-manifest hash. After intake upload succeeds, remove only
   those five temporary URL secrets. Monitor every worker and collect
   `native-diagnostic-*` artifacts for failures. Final build evidence is named
   `combined-laravel-native-parallel-<run>-<attempt>`.

## Tooling validation

Cloud run [43854567511](https://github.com/kitafrica/kit-release-ci/actions/runs/43854567511)
passed all seven independent tooling suites against exact backend native-tool
source `cdf6cb5159d2b024afaa2fb46bfa6c6bd708df3a`: inner gate 85, records 43,
runtime 91, routing 18, release 123, production builder 53, parallel aggregator
12; 425 tests total. The tooling capsule manifest pins each committed blob.
The six CI transport/workflow tests also pass locally. These checks validate
the orchestration; the merged candidate still requires its full qualification.
### Verify a direct package on the target

`verify-direct.py` is a read-only check for an already unpacked private direct artifact.
Use a fresh, root-owned checkout recovered from the original CI-pinned Git bundles;
do not use code extracted from the package as the verifier's source. Supply the raw
input manifest from the workflow's exact CI commit and its independently computed
SHA-256, plus the receipt hash from the downloaded transfer record. Run with
`python3 -I -S -B verify-direct.py --help` for arguments. Success verifies the
pristine artifact, not suite qualification, migration readiness, or traffic promotion.
