import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class InstagramLauncherTests(unittest.TestCase):
    def test_launcher_resolves_project_from_unrelated_working_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "project with spaces"
            script = root / "work" / "auto" / "instagram_tick.sh"
            script.parent.mkdir(parents=True)
            shutil.copy2(ROOT / "work" / "auto" / "instagram_tick.sh", script)
            python = root / ".venv" / "bin" / "python"
            python.parent.mkdir(parents=True)
            python.write_text(
                '#!/bin/bash\nprintf "%s\\n" "$PWD" "$@"\nexit 7\n',
                encoding="utf-8",
            )
            python.chmod(0o755)
            result = subprocess.run(
                ["/bin/bash", str(script), "--asof", "2026-12-22", "--dry-run"],
                cwd="/",
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 7)
            lines = result.stdout.splitlines()
            self.assertEqual(Path(lines[0]).resolve(), root.resolve())
            self.assertEqual(
                lines[1:],
                ["-m", "artrend_mag.instagram",
                 "--asof", "2026-12-22", "--dry-run"],
            )


if __name__ == "__main__":
    unittest.main()
