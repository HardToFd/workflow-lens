"""Real temporary Git repos: exclusions must survive rename and commit history."""
import json
import contextlib
import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from workflow.submission import check_submission, excluded


class SubmissionChecks(unittest.TestCase):
    def test_path_contract(self):
        for path in ('doc/change.md', 'docs/readme.txt', 'README', 'CHANGELOG.md',
                     'test/a.sql', 'src/x_test.go', 'tests/a.php', 'src/a.spec.ts',
                     'testdata/a.json', 'fixtures/a.csv', 'doc/change.DOCX'):
            self.assertIsNotNone(excluded(path, {}), path)
        for path in ('doc/database/a.sql', 'docs/a.SQL', 'internal/main.go', 'app/TestService.php'):
            self.assertIsNone(excluded(path, {}), path)
        self.assertIsNone(excluded('docs/a.md', {'exclude_document_files': False}))
        self.assertIsNone(excluded('tests/a.go', {'exclude_test_files': False}))
        self.assertEqual(excluded('docs/tests/a.sql', {}), 'test')

    def test_staged_history_deletion_and_rename(self):
        with tempfile.TemporaryDirectory(prefix='submission-check-') as tmp:
            root = Path(tmp)
            settings = root / 'config/projects'
            settings.mkdir(parents=True)
            (settings/'index.json').write_text(json.dumps({'projects':[{'name':'demo','detail':'config/projects/demo.json'}]}))
            (settings/'demo.json').write_text('{}')
            repo = root/'repo'; repo.mkdir()
            def git(*args):
                return subprocess.check_output(['git','-C',str(repo),*args],stderr=subprocess.STDOUT).decode().strip()
            git('init','-q'); git('config','user.name','Test'); git('config','user.email','test@example.invalid')
            git('commit','--allow-empty','-qm','base')
            base = git('rev-parse','HEAD')
            (repo/'docs').mkdir()
            (repo/'docs'/'a.sql').write_text('select 1;')
            git('add','docs/a.sql')
            self.assertTrue(check_submission(root,'demo',repo,staged=True)['ok'])
            (repo/'docs'/'a.md').write_text('local only')
            git('add','docs/a.md')
            before = git('diff','--cached','--name-status')
            result = check_submission(root,'demo',repo,staged=True)
            self.assertEqual(result['violations'],[{'path':'docs/a.md','reason':'document'}])
            from workflow.workflowctl import main
            with contextlib.redirect_stdout(io.StringIO()) as output:
                code = main(['--workspace', str(root), 'submission-check', '--project', 'demo',
                             '--repo', str(repo), '--staged'])
            self.assertEqual(code, 2)
            self.assertFalse(json.loads(output.getvalue())['ok'])
            self.assertEqual(before,git('diff','--cached','--name-status'))
            git('commit','-qm','mixed source')
            git('mv','docs/a.md','business.txt')
            result = check_submission(root,'demo',repo,staged=True)
            self.assertIn('docs/a.md',[v['path'] for v in result['violations']])
            git('commit','-qm','rename')
            git('rm','business.txt'); git('commit','-qm','delete')
            result = check_submission(root,'demo',repo,base=base)
            self.assertFalse(result['ok'])  # final diff only has SQL; history still has docs
            self.assertIn('docs/a.md',[v['path'] for v in result['violations']])
            with self.assertRaises(ValueError): check_submission(root,'demo',repo,base='missing-ref')
            with self.assertRaises(ValueError): check_submission(root,'missing',repo,staged=True)
            (settings/'demo.json').write_text('{"delivery_policy":{"exclude_document_files":"false"}}')
            with self.assertRaises(ValueError): check_submission(root,'demo',repo,staged=True)


if __name__ == '__main__':
    unittest.main()
