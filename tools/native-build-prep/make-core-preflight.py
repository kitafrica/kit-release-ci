#!/usr/bin/env python3
"""Pin a reviewed focused preflight to the staged candidate's committed blobs."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess

REPO = Path(__file__).resolve().parents[2]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--sha', required=True)
    parser.add_argument('--add-file', action='append', required=True)
    args = parser.parse_args()
    if not re.fullmatch(r'[0-9a-f]{40}', args.sha):
        raise SystemExit('Supply the complete reviewed final source commit')
    manifest = json.loads((REPO / '.github/native-laravel-inputs.json').read_text())
    if manifest['final_sha'] != args.sha:
        raise SystemExit('Stage the exact final source before pinning its preflight')

    def git(*command):
        return subprocess.check_output(['git', '-C', str(args.source), *command])

    if git('rev-parse', 'HEAD').decode().strip() != args.sha or git('status', '--porcelain=v1', '--untracked-files=all').strip():
        raise SystemExit('The source worktree must be clean at the reviewed commit')
    tree = git('rev-parse', args.sha + '^{tree}').decode().strip()
    if tree != manifest['final_tree']:
        raise SystemExit('Staged source tree does not match the reviewed commit')
    baseline = json.loads((REPO / '.github/core-diagnostic-files.json').read_text())['files']
    files = [*baseline, *args.add_file]
    if len(baseline) != 62 or len(files) != len(set(files)):
        raise SystemExit('Preserve the 62 original files and provide unique additional files')
    hashes = {}
    for name in files:
        if not name.startswith('tests/') or '..' in Path(name).parts or not name.endswith('Test.php'):
            raise SystemExit('Invalid preflight file path')
        entry = git('ls-tree', args.sha, '--', name).decode().strip()
        if not entry.startswith(('100644 blob ', '100755 blob ')):
            raise SystemExit('Every preflight file must be a regular committed source file: ' + name)
        hashes[name] = hashlib.sha256(git('show', args.sha + ':' + name)).hexdigest()
    body = {'format': 'kit-native-core-preflight-v1', 'source_sha': args.sha, 'source_tree': tree,
            'files': files, 'file_sha256': hashes}
    output = REPO / '.github/core-preflight-files.json'
    output.write_text(json.dumps(body, indent=2) + '\n', encoding='utf-8', newline='\n')
    print(json.dumps({'source_sha': args.sha, 'source_tree': tree, 'files': len(files), 'original_files': 62,
                      'additional_files': args.add_file, 'output': str(output)}))


if __name__ == '__main__':
    main()
