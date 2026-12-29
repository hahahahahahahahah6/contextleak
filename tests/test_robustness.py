"""Regression tests for Dockerfile and context matching."""
import os
import tempfile
import unittest

from contextleak import scan
from contextleak.dockerfile import parse_dockerfile
from contextleak.dockerignore import IgnoreMatcher
from contextleak.scan import _glob_match
from contextleak.sensitive import classify


class RobustnessTests(unittest.TestCase):
    def tree(self, files):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        for name, content in files.items():
            path = os.path.join(root.name, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, 'w', encoding='utf-8') as fh:
                fh.write(content)
        return root.name

    def test_copy_globs(self):
        self.assertFalse(_glob_match('*.txt', 'sub/secret.txt'))
        self.assertFalse(_glob_match('?.txt', 'sub/a.txt'))
        self.assertFalse(_glob_match('[ab].txt', 'sub/a.txt'))
        self.assertTrue(_glob_match('src/*', 'src/sub/x.py'))
        self.assertTrue(_glob_match('**/*.txt', 'sub/secret.txt'))

    def test_json_flags_and_shell(self):
        parsed = parse_dockerfile('FROM alpine\nCOPY --chown=app:app ["my file.txt", ".env", "/app/"]\nCOPY "a b" /app/\n')
        self.assertEqual(parsed.instructions[0].sources, ['my file.txt', '.env'])
        self.assertEqual(parsed.instructions[1].sources, ['a b'])

    def test_bom_and_clean_ignore(self):
        parsed = parse_dockerfile('\ufeffFROM alpine\nCOPY . /app\n')
        self.assertEqual(parsed.instructions[0].stage, 'stage-1')
        for pattern in ('\ufeff.env', '/.env', './.env'):
            self.assertTrue(IgnoreMatcher([pattern]).is_excluded('.env'))
        self.assertFalse(IgnoreMatcher(['.env', '!/.env']).is_excluded('.env'))

    def test_sensitive_names(self):
        for name in ('.ENV', '.netrc', '.git-credentials', '.envrc', '.docker/config.json', '.kube/config', '.aws/credentials', 'x.kdbx', '.gnupg/data', '.ssh/other'):
            with self.subTest(name=name):
                self.assertIsNotNone(classify(name))
        for name in ('.ENV.EXAMPLE', '.env.sample', '.env.template', '.env.dist', 'id_rsa.pub', 'id_dsa.pub', 'id_ecdsa.pub', 'id_ed25519.pub', '.ssh/key.pub', '.ssh/config', '.ssh/known_hosts'):
            with self.subTest(name=name):
                self.assertIsNone(classify(name))

    def test_excludes_are_per_instruction(self):
        root = self.tree({'Dockerfile': 'FROM alpine\nCOPY --exclude=.env --exclude=*.key . /a\nCOPY .env /b\n', '.env': '', 'a.key': ''})
        result = scan(root)
        self.assertEqual(len(result.findings), 1)
        self.assertEqual(result.findings[0].instruction.excludes, [])
        self.assertEqual(result.instructions[0].excludes, ['.env', '*.key'])

    def test_variables_and_stages(self):
        text = 'ARG FILE=.env\nFROM alpine\nARG FILE\nENV DIR=secrets NAME .env\nCOPY $FILE ${MISSING:-fallback} /x\nENV DIR secrets\nCOPY ${DIR}/$FILE $UNKNOWN /x\nFROM alpine\nCOPY $FILE /x\n'
        ins = parse_dockerfile(text).instructions
        self.assertEqual(ins[0].sources, ['.env', 'fallback'])
        self.assertEqual(ins[1].sources, ['secrets/.env', ''])
        self.assertEqual(ins[2].sources, [''])
        self.assertFalse(_glob_match('', '.env'))

    def test_specific_ignore_and_explicit_override(self):
        root = self.tree({'Dockerfile': 'FROM alpine\nCOPY . /app\n', 'Dockerfile.dockerignore': '.env\n', '.dockerignore': '', 'override': '', '.env': ''})
        self.assertEqual(scan(root).findings, [])
        self.assertEqual(len(scan(root, ignore_file=os.path.join(root, 'override')).findings), 1)

    def test_missing_and_ignored_warnings(self):
        root = self.tree({'Dockerfile': 'FROM alpine\nCOPY missing /x\nCOPY .env /x\n', '.dockerignore': '.env\n', '.env': ''})
        warnings = scan(root).warnings
        self.assertEqual(len(warnings), 2)
        self.assertIn('matches no files', warnings[0].message)
        self.assertIn('excluded by .dockerignore', warnings[1].message)


if __name__ == '__main__':
    unittest.main()
