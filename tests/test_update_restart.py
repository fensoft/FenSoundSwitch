"""Exercise the PowerShell helper with fake commands, never MSI or the app."""
import base64
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

import updater


@unittest.skipUnless(sys.platform == "win32" and shutil.which("powershell.exe"), "Windows PowerShell required")
class RestartHelperTests(unittest.TestCase):
    def test_only_clean_success_relaunches_and_paths_remain_literal(self):
        installer = Path("C:/Windows/System32/msiexec.exe")
        package = Path("C:/Temp/O'Brien $test/FenSoundSwitch.msi")
        application = Path("C:/Program Files/FenSoundSwitch/FenSoundSwitch.exe")
        script = updater._install_and_restart_script(installer, package, application)
        for code in (0, 1602, 1603, 3010, 1641):
            with self.subTest(exit_code=code):
                mock_commands = """
$calls = [System.Collections.Generic.List[object]]::new()
function Start-Process {
    param($FilePath, $ArgumentList, [switch]$Wait, [switch]$PassThru, $WorkingDirectory)
    $calls.Add(@{file=$FilePath; arguments=$ArgumentList; wait=[bool]$Wait})
    if ($Wait) { [pscustomobject]@{ExitCode=EXIT_CODE} }
}
""".replace("EXIT_CODE", str(code))
                command = mock_commands + script + "ConvertTo-Json -InputObject @($calls.ToArray()) -Compress"
                result = subprocess.run(
                    [shutil.which("powershell.exe"), "-NoProfile", "-NonInteractive", "-EncodedCommand",
                     base64.b64encode(command.encode("utf-16-le")).decode("ascii")],
                    capture_output=True, text=True, timeout=15, check=True,
                    creationflags=0x08000000,
                )
                calls = json.loads(result.stdout)
                self.assertEqual(len(calls), 2 if code == 0 else 1)
                self.assertEqual(calls[0]["file"], str(installer))
                self.assertTrue(calls[0]["wait"])
                self.assertEqual(calls[0]["arguments"], subprocess.list2cmdline(["/i", str(package), "/norestart"]))
                if code == 0:
                    self.assertEqual(calls[1]["file"], str(application))
                    self.assertEqual(calls[1]["arguments"], "--foreground")
