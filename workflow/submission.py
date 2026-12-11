"""Read-only Git path gate. Never stages files or changes repository history."""
import fnmatch
import json
import subprocess
from pathlib import PurePosixPath


def excluded(path, policy):
    parts = PurePosixPath(path.lower()).parts
    name = parts[-1]
    tests = {'test', 'tests', '__tests__', 'testdata', 'fixtures', '__fixtures__'}
    if policy.get('exclude_test_files', True) and (
        tests.intersection(parts[:-1]) or any(fnmatch.fnmatchcase(name, pattern) for pattern in
        ('*_test.go', 'test_*.py', '*_test.py', '*.test.*', '*.spec.*', '*test.php'))
    ):
        return 'test'
    if policy.get('exclude_document_files', True) and (
        (not name.endswith('.sql') and {'doc', 'docs'}.intersection(parts[:-1]))
        or PurePosixPath(name).suffix in {'.md', '.mdx', '.rst', '.adoc', '.doc', '.docx', '.pdf'}
        or name.split('.')[0] in {'readme', 'changelog'}
    ):
        return 'document'
    return None


def check_submission(root, project, repo, staged=False, base=None, head='HEAD'):
    index = json.loads((root / 'config/projects/index.json').read_text(encoding='utf-8'))
    entries = [p for p in index['projects'] if p['name'] == project]
    if len(entries) != 1:
        raise ValueError('project must match one registered project')
    detail = (root / entries[0]['detail']).resolve()
    detail.relative_to(root.resolve() / 'config/projects')
    config = json.loads(detail.read_text(encoding='utf-8'))
    policy = config.get('delivery_policy', {})
    if not isinstance(policy, dict) or any(type(policy.get(k, True)) is not bool for k in
            ('exclude_document_files', 'exclude_test_files')):
        raise ValueError('exclusion settings must be boolean')
    if staged == (base is not None):
        raise ValueError('choose exactly one of --staged or --base')

    def git(*args):
        try:
            result = subprocess.run(['git', '-C', str(repo), *args], capture_output=True, timeout=60)
        except subprocess.TimeoutExpired:
            raise ValueError('Git check timed out; submission is blocked')
        if result.returncode:
            raise ValueError('Git check failed: ' + result.stderr.decode('utf-8', 'replace').strip())
        return result.stdout

    paths = set()
    if staged:
        # Disabling rename detection exposes both source and destination paths.
        paths.update(git('diff', '--cached', '--no-renames', '--name-only', '-z', '--').split(b'\0'))
    else:
        base = git('rev-parse', '--verify', '--end-of-options', base+'^{commit}').decode().strip()
        head = git('rev-parse', '--verify', '--end-of-options', head+'^{commit}').decode().strip()
        git('merge-base', '--is-ancestor', base, head)
        paths.update(git('diff', '--no-renames', '--name-only', '-z', base, head, '--').split(b'\0'))
        # Check every outgoing commit too: add-then-delete must not hide a file.
        for commit in git('rev-list', base+'..'+head).decode().splitlines():
            paths.update(git('diff-tree', '--root', '-m', '-r', '--no-commit-id',
                             '--no-renames', '--name-only', '-z', commit, '--').split(b'\0'))
    violations = []
    for raw in sorted(paths - {b''}):
        path = raw.decode('utf-8', 'strict')
        reason = excluded(path, policy)
        if reason:
            violations.append({'path': path, 'reason': reason})
    return dict(ok=not violations, project=project, repo=str(repo),
                mode='staged' if staged else 'history', base=base, head=head,
                violations=violations, checked_paths=len(paths - {b''}))
