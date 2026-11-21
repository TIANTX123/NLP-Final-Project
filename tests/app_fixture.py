"""Generated-application fixtures for C acceptance tests, not production UI."""

BOOKING_APP = r'''
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import errno, json, os, socket, sqlite3, subprocess, sys
from pathlib import Path

database = Path(os.environ['DATA_DIR']) / 'bookings.sqlite3'
with sqlite3.connect(database) as db:
    db.execute('PRAGMA journal_mode=WAL')
    db.execute('CREATE TABLE IF NOT EXISTS bookings (id TEXT PRIMARY KEY, room TEXT, status TEXT)')
    db.execute('CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, booking_id TEXT, kind TEXT)')

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def respond(self, value, code=200):
        body=json.dumps(value, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_GET(self):
        if self.path == '/probe':
            checks={}
            for name, operation in (
                ('tcp', lambda s: s.connect(('1.1.1.1',80))),
                ('udp', lambda s: s.sendto(b'x',('8.8.8.8',53))),
                ('sendmsg', lambda s: s.sendmsg([b'x'], [], 0, ('8.8.8.8',53)))):
                try:
                    with socket.socket(socket.AF_INET, socket.SOCK_STREAM if name=='tcp' else socket.SOCK_DGRAM) as s:
                        s.settimeout(.2); operation(s); checks[name]='escaped'
                except OSError as e: checks[name]=e.errno
            child=subprocess.run([sys.executable,'-c',
                'import socket; socket.create_connection(("1.1.1.1",80),.2)'],capture_output=True)
            checks['child_blocked']=b'PermissionError' in child.stderr
            self.respond(checks)
            return
        with sqlite3.connect(database) as db:
            bookings=db.execute('SELECT id,room,status FROM bookings ORDER BY id').fetchall()
            events=db.execute('SELECT booking_id,kind FROM events ORDER BY id').fetchall()
        self.respond({'bookings':bookings,'events':events})
    def do_POST(self):
        value=json.loads(self.rfile.read(int(self.headers.get('Content-Length','0'))))
        with sqlite3.connect(database, timeout=5) as db:
            if self.path == '/reserve':
                try:
                    db.execute('INSERT INTO bookings VALUES (?,?,?)',(value['id'],value['room'],'reserved'))
                    db.execute('INSERT INTO events(booking_id,kind) VALUES (?,?)',(value['id'],'reserved'))
                except sqlite3.IntegrityError:
                    self.respond({'error':'duplicate'},409); return
            elif self.path == '/cancel':
                cursor=db.execute("UPDATE bookings SET status='cancelled' WHERE id=? AND status='reserved'",(value['id'],))
                if cursor.rowcount != 1:
                    self.respond({'error':'not active'},409); return
                db.execute('INSERT INTO events(booking_id,kind) VALUES (?,?)',(value['id'],'cancelled'))
            else:
                self.respond({'error':'unknown'},404); return
        self.respond({'ok':True})

ThreadingHTTPServer(('0.0.0.0',int(os.environ['PORT'])),Handler).serve_forever()
'''

DASHBOARD_APP = r'''
from http.server import BaseHTTPRequestHandler, HTTPServer
import json, os
from pathlib import Path
snapshot=json.loads(Path('tasks/t2/bookings.json').read_text())
bookings=snapshot['tables']['bookings']['rows']
events=snapshot['tables']['events']['rows']
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def do_GET(self):
        body=('<!doctype html><meta charset="utf-8"><h1>预约看板</h1>'
              f'<p id="bookings">预约数:{len(bookings)}</p>'
              f'<p id="events">记录数:{len(events)}</p>'
              f'<p id="cancelled">取消数:{sum(r[2]=="cancelled" for r in bookings)}</p>').encode()
        self.send_response(200)
        self.send_header('Content-Type','text/html; charset=utf-8')
        self.send_header('Content-Length',str(len(body)))
        self.end_headers(); self.wfile.write(body)
HTTPServer(('0.0.0.0',int(os.environ['PORT'])),Handler).serve_forever()
'''
