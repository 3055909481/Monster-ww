"""Guard against publishing uncompiled v* tags directly to trigger releases."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ('portable-release.yml', 'offline-release.yml')


class TestReleaseWorkflowGuard(unittest.TestCase):
    def _push_tags(self, text):
        lines = text.splitlines()
        in_on = False
        in_push = False
        in_tags = False
        tags = []
        for line in lines:
            if line.startswith('on:'):
                in_on = True
                continue
            if not in_on:
                continue
            if line and not line.startswith(' ') and not line.startswith('#'):
                break
            if line.startswith('  push:'):
                in_push = True
                continue
            if in_push and re.match(r'^  [a-zA-Z_]', line):
                in_push = False
                in_tags = False
                continue
            if in_push and line.startswith('    tags:'):
                in_tags = True
                continue
            if in_tags:
                m = re.match(r'^      -\s+(.+)$', line)
                if m:
                    tags.append(m.group(1).strip().strip("'\""))
                elif line.strip():
                    break
        self.assertTrue(tags, 'missing on.push.tags entries')
        return tags

    def test_release_workflows_trigger_on_release_prefix_only(self):
        for name in WORKFLOWS:
            text = (ROOT / '.github' / 'workflows' / name).read_text(encoding='utf-8')
            tags = self._push_tags(text)
            self.assertEqual(['release/v*'], tags, f'{name} must trigger on release/v* only, got {tags}')
            self.assertIn("-replace '^release/', ''", text, f'{name} must strip release/ prefix')


if __name__ == '__main__':
    unittest.main()
