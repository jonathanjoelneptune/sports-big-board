from pathlib import Path
import subprocess
import unittest

SOURCE = (Path(__file__).resolve().parents[1]/"cloud/vm/MOUNT-STORAGE.sh").read_text()
CHECK = SOURCE[SOURCE.index("if (( $(blockdev"):SOURCE.index('resize2fs "$root"')]

class RootPartition(unittest.TestCase):
    def probe(self, current, code, message):
        cmd = """set -eu
parent=/dev/mock
root=/dev/mock1
blockdev(){ if [[ "$2" == "$parent" ]]; then echo $((30*1024**3)); else echo "$size"; fi; }
growpart(){ echo "$result"; return "$rc"; }
""" + CHECK
        return subprocess.run(['bash','-c',cmd],env={'size':str(current),'rc':str(code),'result':message},capture_output=True).returncode

    def test_ubuntu_efi_reserve_replay(self):
        self.assertEqual(self.probe(60815327*512,1,'NOCHANGE: cannot grow further'),0)
        self.assertNotEqual(self.probe(18*1024**3,1,'NOCHANGE: blocked'),0)
        self.assertNotEqual(self.probe(60815327*512,2,'FAILED: unknown error'),0)

if __name__ == '__main__':
    unittest.main()
