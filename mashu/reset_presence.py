"""Local owner presence via the OS biometric prompt; never handles passwords."""
import subprocess
import sys
from pathlib import Path


def verify(reason):
    if (sys.platform != 'darwin' or not isinstance(reason, str) or not reason.strip()
            or len(reason) > 400 or any(ord(ch) < 32 for ch in reason)):
        return False
    try:
        result = subprocess.run(['/usr/bin/swift', str(Path(__file__).with_name('reset_presence.swift')), reason],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=100, check=False)
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False
