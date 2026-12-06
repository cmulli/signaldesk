"""Local read-only HTTP viewer checks; no broker connectivity."""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.request import urlopen, Request
from urllib.error import HTTPError
from http.server import ThreadingHTTPServer
from unittest.mock import patch
import SPY_V11_DESK as desk


class DeskTests(unittest.TestCase):
    def test_viewer_routes_and_no_credential_or_order_route(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);(root/'webull_v113_data').mkdir()
            (root/'desk_v11.html').write_text('<!doctype html><title>V11</title>')
            (root/'.env').write_text('NEVER_SERVE_THIS')
            with patch.object(desk,'ROOT',root):
                server=ThreadingHTTPServer(('127.0.0.1',0),desk.Handler)
                thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
                base='http://127.0.0.1:'+str(server.server_port)
                try:
                    with urlopen(base+'/') as response:
                        self.assertEqual(response.status,200)
                        self.assertEqual(response.headers['Cache-Control'],'no-store')
                    with self.assertRaises(HTTPError) as error:urlopen(base+'/state')
                    self.assertEqual(error.exception.code,503)
                    (root/'webull_v113_data'/'desk.json').write_text(json.dumps({'version':'SPY V11.3'}))
                    with urlopen(base+'/state') as response:self.assertEqual(json.load(response)['version'],'SPY V11.3')
                    for path in ('/.env','/../.env','/trade'):
                        with self.assertRaises(HTTPError) as error:urlopen(base+path)
                        self.assertEqual(error.exception.code,404)
                    with self.assertRaises(HTTPError) as error:urlopen(Request(base+'/trade',data=b'{}',method='POST'))
                    self.assertEqual(error.exception.code,405)
                finally:server.shutdown();server.server_close();thread.join()


if __name__=='__main__':unittest.main(verbosity=2)

class HomeScreenTests(unittest.TestCase):
    def test_manifest_icon_and_installation_identity_are_read_only(self):
        server=ThreadingHTTPServer(('127.0.0.1',0),desk.Handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        base='http://127.0.0.1:'+str(server.server_port)
        try:
            with urlopen(base+'/identity') as response:
                self.assertEqual(json.load(response)['version'],'SPY V11.3')
            with urlopen(base+'/manifest.webmanifest') as response:
                self.assertEqual(json.load(response)['display'],'standalone')
            with urlopen(base+'/app-icon.png') as response:
                self.assertEqual(response.read(8),b'\x89PNG\r\n\x1a\n')
            with self.assertRaises(HTTPError):urlopen(base+'/webull_v113_data/state.json')
        finally:server.shutdown();server.server_close();thread.join()

class NewReadOnlyRoutes(unittest.TestCase):
    def test_health_history_ranges_and_post_denial(self):
        from unittest.mock import patch
        import time
        from v11_history import Recorder
        from test_v11_account import ready
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);data=root/'webull_v113_data';data.mkdir()
            e,t=ready();snap={**e.s,'now':time.time(),'spy':None}
            (data/'desk.json').write_text(json.dumps(snap))
            with patch.object(desk,'ROOT',root),patch.object(desk,'DATA',data),patch.object(desk,'CACHE',{}):
                server=ThreadingHTTPServer(('127.0.0.1',0),desk.Handler)
                thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start();base='http://127.0.0.1:'+str(server.server_port)
                try:
                    with urlopen(base+'/health') as res:self.assertEqual(json.load(res)['version'],'SPY V11.3')
                    for period in ('1D','1W','1M','6M','1Y','YTD'):
                        with urlopen(base+'/history?range='+period) as res:self.assertIn('points',json.load(res))
                    with self.assertRaises(HTTPError) as err:urlopen(base+'/history?range=../')
                    self.assertEqual(err.exception.code,400)
                    with self.assertRaises(HTTPError) as err:urlopen(Request(base+'/health',data=b'{}',method='POST'))
                    self.assertEqual(err.exception.code,405)
                finally:server.shutdown();server.server_close();thread.join()
