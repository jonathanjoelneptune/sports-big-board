"""Never mistake an active request, missing counter or paused audit for a stalled board write."""
import sys
from pathlib import Path
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cloud.vm import handoff_checks as checks

ROW = '0: 0100007F:1F90 0100007F:C350 01 000000FF:00000000 00:00000000 0 1 0 927'
STATS = ('0 255 127.0.0.1:8080 127.0.0.1:50000\n'
         ' cubic bytes_sent:900 bytes_acked:900 bytes_received:121 lastsnd:200000 lastrcv:210000 notsent:255\n')


class Drain(unittest.TestCase):
    def sample(self, row=ROW, stats=STATS, ready=True, owned=True):
        with patch.object(Path, 'is_file', return_value=ready), \
             patch.object(Path, 'glob', return_value=['fd']), \
             patch.object(checks.os, 'readlink', return_value='socket:[927]' if owned else 'socket:[900]'), \
             patch.object(checks.subprocess, 'check_output', side_effect=['100', stats]):
            return checks.blocked_writer(row.split())

    def test_requires_every_signal(self):
        self.assertTrue(self.sample())
        self.assertIsNone(self.sample(ready=False))
        self.assertIsNone(self.sample(owned=False))
        for old,new in [(' 01 ', ' 08 '), ('FF:00000000', 'FF:00000001'), ('FF:', '00:'),
                        ('0100007F:C350', '0200007F:C350'), (':1F90', ':1F9B')]:
            self.assertIsNone(self.sample(row=ROW.replace(old,new)))
        for stats in ['', STATS*2, STATS.replace(':50000', ':50001'), STATS.replace('200000','2'),
                      STATS.replace('bytes_acked','unknown'), STATS.replace('notsent:255','notsent:1')]:
            self.assertIsNone(self.sample(stats=stats))

    def drain(self, values, port=8080, extra=''):
        with patch.object(Path, 'read_text', return_value='header\n'+ROW.replace('1F90',format(port,'04X'))+'\n'+extra), \
             patch.object(checks, 'blocked_writer', side_effect=values), \
             patch.object(checks.time, 'monotonic', side_effect=[0,1,61,121,181]), \
             patch.object(checks.time, 'sleep'):
            checks.drain_port(port, 180)

    def test_only_identical_socket_and_counters_under_standby(self):
        sample = self.sample()
        self.drain([sample]*3)
        for change in [None, self.sample(stats=STATS.replace('acked:900','acked:901'))]:
            with self.assertRaises(SystemExit):
                self.drain([sample,change,sample])
        with self.assertRaises(SystemExit):
            self.drain([],8091)
        with self.assertRaises(SystemExit):
            self.drain([],extra=ROW.replace(' 01 ',' 08 '))


if __name__ == '__main__':
    unittest.main()
