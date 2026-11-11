"""Exercise CI release inputs without rebuilding or repeating qualified suites."""
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile
from build_sdk import cache_root, macos_unit_inputs, seed_sdk, run
from runner_inputs import verify_providers, verify_build_tools
from release_common import ROOT, checkout, sha, write
from transition_seed import selected_compiler

host = os.environ['NYRA_CI_HOST']
if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]*', os.environ['NYRA_CI_SOURCE_REF']):
    raise ValueError('invalid source ref')
report = dict(host=host, success=False, complete_suites_repeated=False, compiler_rebuilt=False)
try:
    report.update(verify_providers(host))
    sdk = seed_sdk(host)
    env = verify_build_tools(host, sdk)
    manifest = json.loads((sdk / 'manifest.json').read_text())
    report['seed_version'] = manifest['version']
    report['seed_manifest_sha256'] = sha(sdk / 'manifest.json')
    for name, row in manifest['tools'].items():
        path = sdk / row['path']
        if sha(path) != row['sha256']:
            raise ValueError('pinned seed tool bytes changed')
        result = subprocess.run([str(path), '--version'], capture_output=True, text=True, check=True, timeout=45, env=env)
        report.setdefault('tools', {})[name] = dict(sha256=row['sha256'], version=result.stdout.strip())
    with tempfile.TemporaryDirectory(prefix='nyra-ci-preflight-') as temp:
        source = Path(temp) / 'source'
        commit = checkout(os.environ['NYRA_CI_SOURCE_REF'], source)
        report['source_commit'] = commit
        modules = subprocess.check_output(['git', 'config', '--file', '.gitmodules', '--get-regexp', r'submodule\..*\.path'], cwd=source, text=True)
        paths = [line.split(None, 1)[1] for line in modules.splitlines() if line.split(None, 1)[1].startswith('third_party/')]
        run(['git', 'submodule', 'update', '--init', '--recursive', '--', *paths], source)
        sys.path.insert(0, str(source))
        from tools.build.distribution import validate_public
        validate_public(sdk)
        compiler, selection = selected_compiler(host, source, sdk, cache_root())
        report['bootstrap_selection'] = selection
        report['selected_compiler_version'] = subprocess.check_output(
            [str(compiler), 'version'], text=True, env=env, timeout=45).strip()
        collection = source / 'source/stdlib/public/collection/array.ny'
        if collection.is_file() and '@literal(' in collection.read_text(encoding='utf-8'):
            subprocess.run([str(compiler), 'dump-ast', str(collection)], check=True,
                           stdout=subprocess.DEVNULL, env=env, timeout=45)
        peer_args = macos_unit_inputs(source, host)
        if peer_args:
            from tools.build.bootstrap import _macos_unit_peer_llvm
            _macos_unit_peer_llvm(sdk / 'hosts' / host / 'llvm', peer_args[1])
        command = [sys.executable, '-B', 'build.py', 'bootstrap', '--seed', str(compiler),
                   '--out-dir', str(Path(temp) / 'planned-bootstrap'), '--regression', '--plan',
                   *peer_args]
        run(command, source, env)
    report['success'] = True
finally:
    write(ROOT / 'release-preflight.json', report)
