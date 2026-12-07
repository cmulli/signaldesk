from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit,parse_qs
from datetime import datetime
import json,time
from v11_desktop_support import identity
from v11_storage import read_bytes_shared,retry_permission,diagnostic
from v11_history import load,month_calendar
from v11_monitor import health
from v11_rules import ET
ROOT=Path(__file__).resolve().parent
DATA=ROOT/'webull_v12_data'
CACHE={}
def _calendar_month(query,now):
    raw=(parse_qs(query).get('month') or [''])[0]
    today=datetime.fromtimestamp(now,ET).date()
    if not raw:return today.year,today.month
    parts=raw.split('-')
    if len(parts)!=2 or len(parts[0])!=4:raise ValueError('Invalid month')
    year,month=int(parts[0]),int(parts[1])
    if not (1<=month<=12):raise ValueError('Invalid month')
    return year,month
class Handler(BaseHTTPRequestHandler):
    def reply(self,code,body,kind='application/json'):
        if isinstance(body,(dict,list)):body=json.dumps(body,allow_nan=False).encode()
        self.send_response(code);self.send_header('Content-Type',kind);self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff');self.end_headers();self.wfile.write(body)
    def do_GET(self):
        u=urlsplit(self.path)
        try:
            if u.path=='/identity':return self.reply(200,{'version':'SPY V12','installation':identity(ROOT)})
            if u.path in ('/health','/monitor'):
                try:s=json.loads(read_bytes_shared(DATA/'desk.json'))
                except (OSError,ValueError):s={}
                return self.reply(200,health(s,time.time()))
            if u.path=='/history':
                period=parse_qs(u.query).get('range',['1D'])[0];now=time.time()
                if period not in ('1D','1W','1M','6M','1Y','YTD'):return self.reply(400,{'error':'Invalid range'})
                key=(period,time.strftime('%Y-%m-%d'))
                cached=CACHE.get(key)
                if not cached or now-cached[0]>10:
                    cached=(now,load(DATA/'history',period,now,identity(ROOT)));CACHE[key]=cached
                return self.reply(200,cached[1])
            if u.path=='/calendar':
                now=time.time()
                try:year,month=_calendar_month(u.query,now)
                except ValueError:return self.reply(400,{'error':'Invalid month'})
                today=datetime.fromtimestamp(now,ET).date().isoformat()
                key=('calendar',year,month,today)
                cached=CACHE.get(key)
                if not cached or now-cached[0]>10:
                    cached=(now,month_calendar(DATA/'history',year,month,now,identity(ROOT)));CACHE[key]=cached
                return self.reply(200,cached[1])
            files={'/':('desk_v11.html','text/html; charset=utf-8'),'/state':('webull_v12_data/desk.json','application/json'),
                   '/chart_v11.js':('chart_v11.js','text/javascript'),'/manifest.webmanifest':('manifest.webmanifest','application/manifest+json'),'/app-icon.png':('app-icon.png','image/png')}
            if u.path not in files:return self.reply(404,{'error':'Not found'})
            name,kind=files[u.path];body=retry_permission(lambda:read_bytes_shared(ROOT/name),attempts=4)
            return self.reply(200,body,kind)
        except (OSError,ValueError) as exc:return self.reply(503,{'error':'Snapshot temporarily unavailable','detail':diagnostic(exc)})
    def do_POST(self):self.reply(405,{'error':'Read-only desk; controls are in the local desktop launcher'})
    def log_message(self,*args):pass
if __name__=='__main__':
    print('SPY V12 PAPER desk: http://127.0.0.1:8780 · read-only · private access only')
    ThreadingHTTPServer(('127.0.0.1',8780),Handler).serve_forever()
