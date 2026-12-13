"""Inherited guard regression cases with disposable worktrees and dummy data."""
from __future__ import annotations
import tempfile
import unittest
from pathlib import Path

from core.guards.decision import evaluate

CONFIG = {
    "secret_env": ["SVC_KEY"],
    "export_dirs": ["svc-export/"],
    "write_hosts": [r"api\.example\.com"],
    "client_files": ["scripts/lib/svc_client.py"],
    "apply_scripts": ["scripts/svc.py"],
}
CLIENT = '''class SvcClient:
    def get_item(self, key):
        return self._get(f"/item/{key}")

    def create_item(self, data):
        return self._post("/item", data)

    def _post(self, path, body):
        return request_json("POST", path, body)
'''
SCRIPTS = {
    "scripts/svc.py": "import svc_client\n",
    "scripts/svc-create.py": "from svc_client import SvcClient\nSvcClient().create_item({})\n",
    "scripts/svc-read.py": "from svc_client import SvcClient\nSvcClient().get_item('X-1')\n",
    "scripts/svc-fix.py": "import argparse  # --dry-run\nfrom svc_client import SvcClient\nSvcClient().create_item({})\n",
    "scripts/report.py": "print('local only')\n",
}
# подставные значения собираются по частям, чтобы сам файл не выглядел как хардкод токена
FAKE_NAMED = "SVC_" + "KEY=" + "abcdefghijklmnop12345"
FAKE_GENERIC = "OTHER_" + "TOKEN=" + "abcdefghijklmnop12345"


def make_repo(tmp: Path) -> Path:
    for rel, text in {"scripts/lib/svc_client.py": CLIENT, **SCRIPTS}.items():
        path = tmp / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp


class HookCase(unittest.TestCase):
    config: dict | str | None = CONFIG

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = make_repo(Path(cls.tmp.name))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def decision(self, command: str) -> str:
        return evaluate(command, self.root, self.root, self.config or {})[0]

    def assertDecisions(self, expected: str, commands):
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(self.decision(command), expected)


class WriteGuardTest(HookCase):

    def test_reads_pass(self):
        self.assertDecisions("allow", (
            "python scripts/svc.py digest X-1",
            'python scripts/svc.py create --summary "не путать с --apply"',
            "python scripts/svc-read.py",
            "python scripts/svc-fix.py --dry-run",
            "python scripts/report.py",
            # упоминания пишущих скриптов без запуска
            "git add scripts/svc-create.py scripts/lib/svc_client.py",
            "grep -n def scripts/lib/svc_client.py; cat scripts/svc-create.py | head",
            "git commit -q -F - <<'EOF'\npython scripts/svc.py create --apply\nEOF",
            "python - <<'EOF'\ntext = text.replace('svc.py create', 'затем --apply')\nEOF",
            "curl -s https://api.example.com/item/X-1",
            "Invoke-RestMethod -Uri https://api.example.com/item/1 -Headers $h",
            "curl -X POST https://other.example.org/item",
        ))

    def test_writes_ask(self):
        self.assertDecisions("ask", (
            "python scripts/svc.py create --summary x --apply",
            "Set-Location C:\\repo; python scripts/svc.py update X-1 --apply",
            "python scripts/svc-create.py",
            "python scripts/svc-fix.py",
            "python - <<EOF\nfrom svc_client import SvcClient\nSvcClient().create_item({})\nEOF",
            "python -c \"import svc_client; svc_client.SvcClient().create_item({})\"",
            "curl -X POST https://api.example.com/item",
            "curl -s -d @body.json https://api.example.com/item",
            "Invoke-RestMethod -Method Put -Uri https://api.example.com/item/1",
        ))


class SecretGuardTest(HookCase):

    def test_mentions_pass(self):
        self.assertDecisions("allow", (
            "git commit -q -F - <<'EOF'\nraw data goes to svc-export/X-1.json\nEOF",
            'git commit -m "results go to svc-export/X-1"',
            "python - <<'EOF'\nprint('git add svc-export/ is blocked by the hook')\nEOF",
            "grep -rn svc-export/ .gitignore",
            "$env:SVC_KEY | Out-Null",
        ))

    def test_denied(self):
        self.assertDecisions("deny", (
            "git add svc-export/X-1.json",
            "git add -f svc-export",
            "git -C C:/repo add svc-export/run.json",
            "echo " + FAKE_NAMED,
            "echo " + FAKE_GENERIC,
            "curl -H 'Authorization: Bearer abcdefghijklmnopqrstu' https://x",
        ))


class EmptyConfigTest(HookCase):
    """Шаблон по умолчанию: систем нет, проверяются только литералы токенов."""

    config = None

    def test_write_guard_silent(self):
        self.assertDecisions("allow", (
            "python scripts/svc-create.py",
            "curl -X POST https://api.example.com/item",
        ))

    def test_secret_guard_generic_only(self):
        self.assertDecisions("allow", ("git add svc-export/X-1.json", "echo " + FAKE_NAMED))
        self.assertDecisions("deny", ("echo " + FAKE_GENERIC,))


class BrokenConfigTest(HookCase):
    """Опечатка в config.json не должна молча выключать защиту."""

    config = '{"write_hosts": ["api\\.example\\.com"]}'  # \. — недопустимая escape-последовательность JSON

    def test_broken_config_denies_commands(self):
        self.assertDecisions("deny", ("python scripts/report.py", "git status"))

    def test_broken_config_denies_tokens(self):
        self.assertDecisions("deny", ("echo " + FAKE_GENERIC,))
        self.assertDecisions("deny", ("git status",))


if __name__ == "__main__":
    unittest.main()
