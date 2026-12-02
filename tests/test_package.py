"""tools/package.ps1 on a stand-in exe: the right files, nothing extra, and checksums other tools can read."""
import hashlib
import os
import shutil
import subprocess
import tempfile
import unittest
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")


@unittest.skipUnless(os.name == "nt" and POWERSHELL, "needs Windows PowerShell")
class PackageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.exe = os.path.join(self.tmp, "Loud.exe")
        with open(self.exe, "wb") as f:
            f.write(b"MZ stand-in, not a real program")
        self.out = os.path.join(self.tmp, "release")

    def package(self, version):
        # Mimic CI: Windows PowerShell started from a PowerShell 7 session inherits a PSModulePath without its own modules.
        env = dict(os.environ, PSModulePath=os.path.join(self.tmp, "no-modules"))
        return subprocess.run([POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                               os.path.join(ROOT, "tools", "package.ps1"), "-Version", version,
                               "-Exe", self.exe, "-Out", self.out], capture_output=True, text=True, timeout=120, env=env)

    def test_release_files_and_zip_contents(self):
        result = self.package("9.9.9")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sorted(os.listdir(self.out)),
                         ["Loud-9.9.9.zip", "Loud-9.9.9.zip.sha256", "Loud.exe", "Loud.exe.sha256"])
        with zipfile.ZipFile(os.path.join(self.out, "Loud-9.9.9.zip")) as z:
            names = z.namelist()
        top = {n.split("/", 2)[1] for n in names}
        self.assertEqual(top, {"Loud.exe", "README.txt", "LICENSE", "Licenses", "Docs"})
        self.assertIn("Loud-9.9.9/Licenses/THIRD-PARTY-NOTICES.txt", names)
        self.assertIn("Loud-9.9.9/Docs/CHANGELOG.txt", names)
        self.assertFalse([n for n in names if n.endswith((".md", ".ps1", ".bat", ".py"))])

    def test_checksums_match_and_use_lf(self):
        self.assertEqual(self.package("9.9.9").returncode, 0)
        for name in ("Loud.exe", "Loud-9.9.9.zip"):
            path = os.path.join(self.out, name)
            with open(path + ".sha256", "rb") as f:
                line = f.read()
            with open(path, "rb") as f:
                digest = hashlib.sha256(f.read()).hexdigest()
            self.assertEqual(line, f"{digest}  {name}\n".encode())

    def test_refuses_an_unsafe_version(self):
        result = self.package("1.0;calc")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(os.path.exists(self.out))


class PublishedTextTests(unittest.TestCase):
    def test_docs_are_plain_text(self):
        for folder, _, files in os.walk(ROOT):
            if any(part in folder for part in (".git", ".venv", "build", "release", "__pycache__")):
                continue
            for name in files:
                self.assertFalse(name.endswith(".md"), os.path.join(folder, name))


if __name__ == "__main__":
    unittest.main()
