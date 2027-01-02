"""Opted-in browser reads. No public endpoint or disk volume needed."""
import sys
import unittest
from pathlib import Path
from urllib.parse import urlencode
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import test_media_storage_v6119 as storage

HOST="espnmedia-cdn.akamaized.net"
URL="https://"+HOST+"/fixture.mp4"
MIB=1024*1024


class Window(unittest.TestCase):
    setUpClass=classmethod(storage.MediaStorageChecks.setUpClass.__func__)
    patch=storage.MediaStorageChecks.patch

    def setUp(self):
        storage.MediaStorageChecks.setUp(self)
        self.s=storage.s

    def test_only_open_board_reads(self):
        f=self.s._board_media_range
        enabled={"window":["1"]}
        for original in (None,"","bytes=-25","bytes=0-49","bytes=0-1,2-3","bytes=bad-"):
            self.assertEqual(f(original,HOST,enabled),original)
        for host,q in ((HOST,{}),(HOST,{"window":["0"]}),(HOST,{"window":["1","1"]}),
                       (HOST+".example.com",enabled),("www.mlb.com",enabled)):
            self.assertEqual(f("bytes=0-",host,q),"bytes=0-")
        for offset,amount in ((0,4),(4,12),(16,16),(55,16)):
            self.assertEqual(f("bytes=%d-"%(offset*MIB),HOST,enabled),
                             f"bytes={offset*MIB}-{(offset+amount)*MIB-1}")

    def test_exact_upstream_and_cached_final_range(self):
        h=storage.request()
        h.path="/api/media?"+urlencode(dict(url=URL,eventId="123",window=1))
        h.headers["Range"]="bytes=0-"
        headers={}
        h.send_header=headers.__setitem__
        reply=storage.Reply(b"A"*64)
        reply.status=206
        reply.headers["Content-Range"]="bytes 0-63/64"
        with patch.object(self.s,"urlopen",return_value=reply) as fetch:
            self.s.Handler.do_GET(h)
        self.assertEqual(fetch.call_args.args[0].get_header("Range"),"bytes=0-4194303")
        self.assertEqual(h.wfile.getvalue(),b"A"*64)
        self.assertEqual(headers["Content-Range"],"bytes 0-63/64")
        h.headers["Range"]="bytes=50-"
        h.wfile=storage.io.BytesIO()
        with patch.object(self.s,"urlopen",side_effect=AssertionError("cache miss")):
            self.s.Handler.do_GET(h)
        self.assertEqual(headers["Content-Range"],"bytes 50-63/64")
        self.assertEqual(h.wfile.getvalue(),b"A"*14)


if __name__=="__main__":
    unittest.main()
