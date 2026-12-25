"""Bound untrusted inputs and restrict probes to public HTTP(S).
Defense in depth, not a DNS-pinned sandbox for FFmpeg's nested requests.
"""
import gzip
import io
import ipaddress
import re
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

PLAYLIST_LIMIT=32*1024*1024
EPG_LIMIT=128*1024*1024
XML_LIMIT=1024*1024*1024
URL_RE=re.compile(r"https?://[^\s<>'\"]+",re.I)

def redacted(text):
    def clean(m):
        try:
            u=urlsplit(m[0])
            return u.scheme+"://"+(u.hostname or "[host]")+"/[redacted]"
        except ValueError:return "[redacted URL]"
    return URL_RE.sub(clean,str(text)).replace("\r"," ").replace("\n"," ")

def public_url(url):
    if not isinstance(url,str) or len(url)>8192 or "\\" in url or any(c.isspace() or ord(c)<32 or ord(c)==127 for c in url):
        return False
    try:
        u=urlsplit(url)
        host=(u.hostname or "").rstrip(".").lower()
        if u.scheme not in ("http","https") or not host or u.username is not None or u.password is not None:
            return False
        port=u.port
        if u.netloc.endswith(":") or port==0 or "%" in host:
            return False
        if host=="localhost" or host.endswith((".localhost",".local",".internal",".home.arpa")):
            return False
        try:
            ip=ipaddress.ip_address(host)
            return ip.is_global and not ip.is_multicast
        except ValueError:
            if ":" in host or "%" in host or re.fullmatch(r"(?:0x[0-9a-f]+|\d+)(?:\.(?:0x[0-9a-f]+|\d+))*",host):
                return False
            # Reject single-label names (including nested-scheme typos), empty
            # labels and invalid DNS authority syntax. This is not a DNS sandbox.
            ascii_host=host.encode("idna").decode("ascii")
            return len(ascii_host)<=253 and "." in ascii_host and all(
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?",label,re.I)
                for label in ascii_host.split("."))
    except (ValueError,UnicodeError):
        return False

def require_url(url):
    if not public_url(url):
        raise ValueError("Unsafe or unsupported HTTP(S) URL")

class PublicRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        require_url(newurl)
        next_req=super().redirect_request(req,fp,code,msg,headers,newurl)
        # Redirects across scheme, host or effective port must not carry
        # credentials, referer tokens, cache validators or custom headers.
        # urllib normalizes header casing, so compare case-insensitively and
        # remove the actual stored key rather than a guessed capitalization.
        def origin(url):
            u=urlsplit(url)
            return u.scheme, u.hostname, u.port or (443 if u.scheme=="https" else 80)
        if next_req and origin(req.full_url)!=origin(newurl):
            safe={"user-agent","accept","accept-encoding","range"}
            for h in set(next_req.headers) | set(next_req.unredirected_hdrs):
                if h.lower() not in safe:
                    next_req.remove_header(h)
        return next_req

_OPENER=urllib.request.build_opener(PublicRedirect())
def open_url(req,timeout):
    require_url(req.full_url if hasattr(req,"full_url") else req)
    return _OPENER.open(req,timeout=timeout)

def local_path(root,url):
    root=Path(root).resolve()
    p=(root/url).resolve()
    if not p.is_relative_to(root):
        raise ValueError("Local source escapes repository")
    if p.suffix.lower() not in (".m3u",".m3u8",".xml",".gz"):
        raise ValueError("Local source must be a playlist or XMLTV file")
    return p

def read_limited(stream,limit,deadline=None):
    out=bytearray()
    read=getattr(stream,"read1",stream.read)
    while True:
        if deadline is not None and time.monotonic()>deadline:
            raise TimeoutError("Upstream response exceeded total time budget")
        data=read(min(256*1024,limit+1-len(out)))
        if not data:return bytes(out)
        out.extend(data)
        if len(out)>limit:raise ValueError("Upstream response exceeds size limit")

def decode_playlist(raw):
    if len(raw)>PLAYLIST_LIMIT:raise ValueError("Playlist exceeds size limit")
    if raw[:2]==b"\x1f\x8b":
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
            raw=read_limited(stream,PLAYLIST_LIMIT)
    return raw.decode("utf-8-sig",errors="replace")

class BoundedXML:
    def __init__(self,stream,limit=XML_LIMIT):
        self.stream=stream
        self.remaining=limit
    def read(self,size=-1):
        size=self.remaining+1 if size<0 else min(size,self.remaining+1)
        data=self.stream.read(size)
        self.remaining-=len(data)
        if self.remaining<0:raise ValueError("Uncompressed XMLTV exceeds size limit")
        return data
    def __enter__(self):return self
    def __exit__(self,*exc):self.stream.close()

def safe_header(value):
    return isinstance(value,str) and len(value)<=4096 and not any(ord(c)<32 or ord(c)==127 for c in value)
