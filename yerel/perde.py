"""Perde: YouTube videosunu bu bilgisayara çeker, kendi oynatıcısında açar.
Yalnızca bu bilgisayardan erişilir (127.0.0.1)."""
import json, os, queue, re, shutil, sys, threading, time, urllib.request, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / 'lib'))
import imageio_ffmpeg
import yt_dlp
from yt_dlp.utils import DownloadCancelled

VIDEOS = HERE / 'Videolar'
DATA = HERE / 'veri'          # kapaklar, altyazılar, liste
TEMP = DATA / 'gecici'        # yarım kalan indirmeler
INDEX = DATA / 'liste.json'
PORTS = range(8777, 8787)
ID = re.compile(r'[\w-]{11}', re.ASCII)
lock = threading.RLock()
jobs, todo = {}, queue.Queue()


class Problem(Exception):
    """Kullanıcıya olduğu gibi gösterilecek hata."""


# ---------- liste ----------
def load():
    try:
        return json.loads(INDEX.read_text('utf-8'))
    except FileNotFoundError:
        return {}


def store(items):
    tmp = INDEX.with_suffix('.tmp')
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=1), 'utf-8')
    os.replace(tmp, INDEX)


def state():
    with lock:
        videos = [{k: v[k] for k in ('id', 'title', 'channel', 'dur', 'size', 'added', 'subs', 'height')}
                  | {'auto': v.get('auto', [])} for v in load().values() if (VIDEOS / v['file']).is_file()]
        active = [{k: v for k, v in j.items() if k[0] != '_'} for j in jobs.values()]
    videos.sort(key=lambda v: -v['added'])
    return {'app': 'perde', 'videos': videos, 'jobs': active, 'free': shutil.disk_usage(HERE).free}


# ---------- indirme ----------
ERRORS = [
    ('confirm your age', 'Bu video yaş sınırlı, giriş yapmadan indirilemiyor.'),
    ('not a bot', 'YouTube şu an indirmeyi engelliyor. Biraz bekleyip yeniden dene.'),
    ('private video', 'Bu video gizli.'),
    ('members', 'Bu video yalnızca kanal üyelerine açık.'),
    ('copyright', 'Bu video telif nedeniyle kapatılmış.'),
    ('country', 'Bu video bulunduğun ülkede kapalı.'),
    ('unavailable', 'Bu video silinmiş ya da kullanılamıyor.'),
    ('removed', 'Bu video kaldırılmış.'),
    ('getaddrinfo', 'İnternete ulaşılamadı.'),
    ('timed out', 'Bağlantı zaman aşımına uğradı. Yeniden dene.'),
    ('no space', 'Diskte yer kalmadı.'),
]


def explain(err):
    if isinstance(err, Problem):
        return str(err)
    text = re.sub(r'\x1b\[[\d;]*m', '', str(err))
    for key, message in ERRORS:
        if key in text.lower():
            return message
    return 'Video indirilemedi. Guncelle dosyasını çalıştırıp yeniden dene. Ayrıntı: ' + text[:200]


class Quiet:
    def debug(self, m): pass
    def info(self, m): pass
    def warning(self, m): pass
    def error(self, m): pass


def pick_subs(info):
    """Önce elle hazırlanmış Türkçe ve İngilizce; yoksa otomatik olanlar."""
    found = {}
    for auto, source in enumerate((info.get('subtitles') or {}, info.get('automatic_captions') or {})):
        for lang in ('tr', 'en'):
            key = next((k for k in source if k == lang or k.startswith(lang + '-')), None)
            vtt = key and next((f for f in source[key] if f.get('ext') == 'vtt' and f.get('url')), None)
            if vtt and lang not in found:
                found[lang] = (vtt['url'], bool(auto))
    return found


def fetch(job):
    vid = job['id']
    temp = TEMP / vid
    got = {}

    def check():
        if job['_stop']:
            raise DownloadCancelled('iptal')

    def progress(d):
        check()
        got[d.get('filename')] = d.get('downloaded_bytes') or 0
        total = max(job['_total'], sum(got.values()), 1)
        job.update(status='iniyor', p=round(min(sum(got.values()) / total, 1) * 100, 1),
                   speed=d.get('speed') or 0, left=max(0, total - sum(got.values())))

    def after(d):
        check()
        job.update(status='birlesiyor', p=100)

    options = {
        'quiet': True, 'noprogress': True, 'no_warnings': True, 'logger': Quiet(),
        'noplaylist': True, 'format': 'bv*+ba/b', 'merge_output_format': 'mp4',
        'format_sort': ['res:1080', 'vcodec:h264', 'acodec:aac', 'ext:mp4:m4a'],
        'outtmpl': '%(title).100B [%(id)s].%(ext)s', 'windowsfilenames': True,
        'paths': {'home': str(VIDEOS), 'temp': str(temp)},
        'ffmpeg_location': imageio_ffmpeg.get_ffmpeg_exe(),
        'js_runtimes': {'node': {}, 'deno': {}},
        'progress_hooks': [progress], 'postprocessor_hooks': [after],
        'socket_timeout': 20, 'retries': 5, 'concurrent_fragment_downloads': 4,
    }
    try:
        with yt_dlp.YoutubeDL(options) as y:
            job['status'] = 'hazirlaniyor'
            info = y.extract_info('https://www.youtube.com/watch?v=' + vid, download=False)
            check()
            job['title'] = info.get('title') or vid
            if info.get('live_status') in ('is_live', 'is_upcoming', 'post_live'):
                raise Problem('Canlı yayın sürerken indirilemez. Bitince yeniden dene.')
            parts = info.get('requested_formats') or [info]
            job['_total'] = sum(f.get('filesize') or f.get('filesize_approx') or 0 for f in parts)
            if job['_total'] * 2 + 500_000_000 > shutil.disk_usage(HERE).free:
                raise Problem('Diskte bu video için yeterli yer yok.')

            def grab(url, name):
                try:
                    with y.urlopen(url) as r:
                        data = r.read()
                    if name.endswith('.vtt'):      # sola yapıştıran konum ayarlarını at
                        data = re.sub(rb'(?m)^([\d:.]+ --> [\d:.]+)[^\r\n]*', rb'\1', data)
                    (DATA / name).write_bytes(data)
                    return True
                except Exception:
                    return False           # kapak ve altyazı olmasa da video izlenir

            found = pick_subs(info)
            subs = [lang for lang, (url, _) in found.items() if grab(url, f'{vid}.{lang}.vtt')]
            grab(f'https://i.ytimg.com/vi/{vid}/mqdefault.jpg', f'{vid}.jpg')
            check()
            done = y.process_ie_result(info, download=True)
        path = Path(done['requested_downloads'][0]['filepath'])
        with lock:
            items = load()
            items[vid] = {'id': vid, 'title': job['title'], 'channel': info.get('channel') or '',
                          'dur': info.get('duration') or 0, 'height': done.get('height') or 0,
                          'file': path.name, 'size': path.stat().st_size, 'subs': subs,
                          'auto': [lang for lang in subs if found[lang][1]], 'added': time.time()}
            store(items)
            jobs.pop(vid, None)
    finally:
        shutil.rmtree(temp, ignore_errors=True)


def worker():
    while True:
        job = todo.get()
        if job['_stop']:
            continue
        try:
            fetch(job)
        except DownloadCancelled:
            with lock:
                if jobs.get(job['id']) is job:
                    jobs.pop(job['id'])
        except Exception as err:
            if job['_stop']:
                with lock:
                    if jobs.get(job['id']) is job:
                        jobs.pop(job['id'])
            else:
                job.update(status='hata', error=explain(err))


# ---------- istekler ----------
def start(vid):
    with lock:
        item = load().get(vid)
        if item and (VIDEOS / item['file']).is_file():
            return
        old = jobs.get(vid)
        if old and old['status'] != 'hata':
            return
        job = {'id': vid, 'title': '', 'status': 'sirada', 'p': 0, 'speed': 0, 'left': 0,
               'error': '', '_stop': False, '_total': 0}
        jobs[vid] = job
        todo.put(job)


def cancel(vid):
    with lock:
        job = jobs.get(vid)
        if job:
            job['_stop'] = True
            if job['status'] in ('sirada', 'hata'):
                jobs.pop(vid)
            else:
                job['status'] = 'iptal'


def delete(vid):
    with lock:
        items = load()
        item = items.get(vid)
        if not item:
            return
        (VIDEOS / item['file']).unlink(missing_ok=True)
        for name in [f'{vid}.jpg'] + [f'{vid}.{lang}.vtt' for lang in ('tr', 'en')]:
            (DATA / name).unlink(missing_ok=True)
        del items[vid]
        store(items)


def byte_range(header, size):
    """'bytes=a-b' -> (ilk, son); başlık yoksa None; karşılanamıyorsa False."""
    m = re.fullmatch(r'bytes=(\d*)-(\d*)', header or '')
    if not m or m.groups() == ('', ''):
        return None
    a, b = m.groups()
    if a == '':
        first, last = max(0, size - int(b)), size - 1
        return (first, last) if int(b) else False
    first, last = int(a), min(int(b) if b else size - 1, size - 1)
    return (first, last) if first <= last else False


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *a): pass

    def allowed(self):
        # Başka bir sitenin bu programa istek göndermesini engeller
        port = self.server.server_address[1]
        if self.headers.get('Host') in (f'127.0.0.1:{port}', f'localhost:{port}'):
            return True
        self.reply(403, b'')
        return False

    def reply(self, code, body, kind='text/plain; charset=utf-8', cache='no-store'):
        self.send_response(code)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', cache)
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def json(self, data, code=200):
        self.reply(code, json.dumps(data, ensure_ascii=False).encode(), 'application/json; charset=utf-8')

    def do_HEAD(self): self.do_GET()

    def do_GET(self):
        if not self.allowed():
            return
        path = self.path.split('?')[0]
        if path == '/':
            return self.reply(200, (HERE / 'index.html').read_bytes(), 'text/html; charset=utf-8')
        if path == '/api/state':
            return self.json(state())
        if m := re.fullmatch(r'/video/([\w-]{11})', path, re.ASCII):
            return self.video(m[1])
        if m := re.fullmatch(r'/veri/([\w-]{11}(?:\.jpg|\.(?:tr|en)\.vtt))', path, re.ASCII):
            file = DATA / m[1]
            if file.is_file():
                kind = 'image/jpeg' if file.suffix == '.jpg' else 'text/vtt; charset=utf-8'
                return self.reply(200, file.read_bytes(), kind)
        self.reply(404, b'')

    def video(self, vid):
        with lock:
            item = load().get(vid)
        file = item and VIDEOS / item['file']
        if not file or not file.is_file():
            return self.reply(404, b'')
        size = file.stat().st_size
        part = byte_range(self.headers.get('Range'), size)
        if part is False:
            self.send_response(416)
            self.send_header('Content-Range', f'bytes */{size}')
            self.send_header('Content-Length', '0')
            return self.end_headers()
        first, last = part or (0, size - 1)
        self.send_response(206 if part else 200)
        self.send_header('Content-Type', {'.webm': 'video/webm', '.mkv': 'video/x-matroska'}.get(file.suffix, 'video/mp4'))
        self.send_header('Accept-Ranges', 'bytes')
        self.send_header('Content-Length', str(last - first + 1))
        if part:
            self.send_header('Content-Range', f'bytes {first}-{last}/{size}')
        self.end_headers()
        if self.command == 'HEAD':
            return
        # Dosya her parçada açılıp kapanır; duraklatılmış bir sekme silmeyi engellemez
        try:
            while first <= last:
                with file.open('rb') as f:
                    f.seek(first)
                    chunk = f.read(min(1 << 20, last - first + 1))
                if not chunk:
                    break
                self.wfile.write(chunk)
                first += len(chunk)
        except OSError:                    # sarınca tarayıcı bağlantıyı bırakır ya da video silinir
            pass
        if first <= last:
            self.close_connection = True

    def do_POST(self):
        size = int(self.headers.get('Content-Length') or 0)
        body = self.rfile.read(min(size, 10_000))
        if not self.allowed():
            return
        if self.headers.get('X-Perde') != '1':
            return self.reply(403, b'')
        if self.path == '/api/folder':
            os.startfile(VIDEOS)
            return self.json({})
        try:
            vid = json.loads(body)['id']
        except (ValueError, KeyError, TypeError):
            vid = ''
        action = {'/api/get': start, '/api/cancel': cancel, '/api/delete': delete}.get(self.path)
        if not action or not isinstance(vid, str) or not ID.fullmatch(vid):
            return self.json({'error': 'Geçersiz istek.'}, 400)
        try:
            action(vid)
        except PermissionError:
            return self.json({'error': 'Dosya şu an kullanımda. Videoyu kapatıp yeniden dene.'}, 409)
        self.json(state())


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False            # Windows'ta iki kopya aynı kapıyı paylaşmasın

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


def running(port):
    try:
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/state', timeout=2) as r:
            return json.load(r).get('app') == 'perde'
    except Exception:
        return False


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    show = '--sessiz' not in sys.argv
    for folder in (VIDEOS, DATA):
        folder.mkdir(exist_ok=True)
    for port in PORTS:
        url = f'http://127.0.0.1:{port}/'
        try:
            server = Server(('127.0.0.1', port), Handler)
            break
        except OSError:
            if running(port):
                print('Perde zaten açık:', url)
                if show:
                    webbrowser.open(url)
                return
    else:
        sys.exit('Perde açılamadı: 8777-8786 arası kapıların hepsi dolu.')
    shutil.rmtree(TEMP, ignore_errors=True)
    threading.Thread(target=worker, daemon=True).start()
    print(f'\n  Perde çalışıyor: {url}\n\n  Bu pencere açık kaldığı sürece izleyebilirsin.\n  Kapatmak için bu pencereyi kapat.\n')
    if show:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
