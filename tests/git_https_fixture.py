"""Test-only HTTPS smart-Git server on an internal Docker network. No host ports."""

import json
from pathlib import Path
import subprocess
import time
from uuid import uuid4

from local_tools import GitCredentials, GitRemote


SERVER = r'''
import base64, http.server, json, os, pathlib, re, ssl, subprocess, threading, time, urllib.parse
root = pathlib.Path('/srv')
(root/'repos').mkdir()
subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','2',
 '-keyout','/srv/key.pem','-out','/srv/cert.pem','-subj','/CN=git-test',
 '-addext','subjectAltName=DNS:git-test'], check=True, capture_output=True)
authorization = 'Basic ' + base64.b64encode(b'tester:test-token-never-persist').decode()
mutex = threading.Lock()
class Handler(http.server.BaseHTTPRequestHandler):
 def log_message(self, *args): pass
 def respond(self, status, body=b'', headers=()):
  self.send_response(status)
  for key,value in headers: self.send_header(key,value)
  self.send_header('Content-Length',str(len(body))); self.end_headers(); self.wfile.write(body)
 def do_GET(self): self.handle_git()
 def do_POST(self): self.handle_git()
 def handle_git(self):
  parsed=urllib.parse.urlsplit(self.path)
  match=re.fullmatch(r'/(repo[0-9a-f]+[.]git)/(info/refs|git-receive-pack|git-upload-pack)',parsed.path)
  if not match: self.respond(404); return
  repo=match[1]
  if self.headers.get('Authorization') != authorization:
   self.respond(401,b'', [('WWW-Authenticate','Basic realm="test"')]); return
  fault=root/(repo+'.fault.json')
  mode=json.loads(fault.read_text()) if fault.exists() else {}
  if mode.get('redirect'):
   self.respond(302,b'', [('Location','https://unapproved.invalid/repo.git')]); return
  if mode.get('read_unavailable') and self.command=='GET': self.respond(503,b'test-token-never-persist'); return
  if mode.get('race_ref') and 'service=git-receive-pack' in parsed.query:
   subprocess.run(['git','--git-dir=/srv/repos/'+repo,'update-ref',mode['race_ref'],mode['race_oid']],check=True)
  if self.headers.get('Transfer-Encoding'): self.respond(400); return
  length=int(self.headers.get('Content-Length','0'))
  if not 0 <= length <= 24*1024*1024: self.respond(413); return
  data=self.rfile.read(length)
  if self.command=='POST' and match[2]=='git-receive-pack':
   with mutex:
    counter=root/(repo+'.count')
    counter.write_text(str(int(counter.read_text() if counter.exists() else '0')+1))
   if mode.get('reject_push'): self.respond(500,b'test-token-never-persist'); return
  env={'PATH':'/usr/bin:/bin','HOME':'/tmp/no-home','GIT_CONFIG_NOSYSTEM':'1',
       'GIT_CONFIG_GLOBAL':'/dev/null','GIT_PROJECT_ROOT':'/srv/repos','GIT_HTTP_EXPORT_ALL':'1',
       'PATH_INFO':parsed.path,'QUERY_STRING':parsed.query,'REQUEST_METHOD':self.command,
       'CONTENT_TYPE':self.headers.get('Content-Type',''),'CONTENT_LENGTH':str(length),
       'REMOTE_USER':'tester','REMOTE_ADDR':'127.0.0.1'}
  result=subprocess.run(['git','http-backend'], input=data,capture_output=True,env=env,timeout=15)
  if result.returncode: self.respond(500); return
  if self.command=='POST' and match[2]=='git-receive-pack' and mode.get('lose_ack'):
   if mode.get('block_verify'): fault.write_text(json.dumps({'read_unavailable':True}))
   self.close_connection=True; return
  if self.command=='POST' and match[2]=='git-receive-pack' and mode.get('slow_ack'):
   time.sleep(mode['slow_ack'])
  headers, body=result.stdout.split(b'\r\n\r\n',1) if b'\r\n\r\n' in result.stdout else result.stdout.split(b'\n\n',1)
  pairs=[]; status=200
  for line in headers.decode().splitlines():
   key,value=line.split(':',1)
   if key.lower()=='status': status=int(value.strip().split()[0])
   else: pairs.append((key,value.strip()))
  self.respond(status,body,pairs)
server=http.server.ThreadingHTTPServer(('0.0.0.0',8443),Handler)
context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); context.load_cert_chain('/srv/cert.pem','/srv/key.pem')
server.socket=context.wrap_socket(server.socket,server_side=True)
(root/'ready').write_text('ready')
server.serve_forever()
'''


class HTTPSGitFixture:
    def __init__(self, image):
        self.image = image
        self.name = "nlp-c-remote-test-" + uuid4().hex
        self.network = self.name + "-net"

    @staticmethod
    def docker(*arguments):
        return subprocess.run(["docker", *arguments], check=True, capture_output=True, text=True, timeout=20).stdout

    def start(self):
        self.docker("network", "create", "--internal", self.network)
        try:
            self.docker("run", "-d", "--rm", "--pull=never", "--name", self.name,
                        "--network", self.network, "--network-alias", "git-test", "--read-only",
                        "--user=65534:65534", "--cap-drop=ALL", "--security-opt=no-new-privileges:true",
                        "--pids-limit=64", "--memory=256m", "--cpus=1",
                        "--tmpfs", "/srv:rw,nosuid,nodev,size=64m,mode=1777",
                        "--tmpfs", "/tmp:rw,nosuid,nodev,size=32m,mode=1777",
                        "--entrypoint=python", self.image, "-I", "-B", "-u", "-c", SERVER)
            for _ in range(50):
                found = subprocess.run(["docker", "exec", self.name, "test", "-f", "/srv/ready"],
                                       capture_output=True, timeout=5)
                if found.returncode == 0:
                    self.ca = self.docker("exec", self.name, "cat", "/srv/cert.pem")
                    return self
                time.sleep(.1)
            raise RuntimeError("HTTPS fixture did not start: " + self.docker("logs", self.name)[-1000:])
        except BaseException:
            self.stop()
            raise

    def stop(self):
        subprocess.run(["docker", "rm", "-f", self.name], capture_output=True, timeout=10)
        self.docker("network", "rm", self.network)

    def new_repository(self):
        name = "repo" + uuid4().hex + ".git"
        self.docker("exec", self.name, "git", "init", "--bare", "--template=", "/srv/repos/" + name)
        self.git(name, "config", "http.receivepack", "true")
        return name

    def policy(self, repository, **kwargs):
        return GitRemote("https://git-test:8443/" + repository, network=self.network, ca_certificate=self.ca,
                         credential_provider=lambda url: GitCredentials("tester", "test-token-never-persist"), **kwargs)

    def git(self, repository, *args):
        return self.docker("exec", self.name, "git", "--git-dir=/srv/repos/" + repository, *args)

    def fault(self, repository, **values):
        source = "from pathlib import Path; Path(" + repr("/srv/" + repository + ".fault.json") + ").write_text(" + repr(json.dumps(values)) + ")"
        self.docker("exec", self.name, "python", "-c", source)

    def pushes(self, repository):
        source = "from pathlib import Path; p=Path(" + repr("/srv/" + repository + ".count") + "); print(p.read_text() if p.exists() else '0')"
        return int(self.docker("exec", self.name, "python", "-c", source))
