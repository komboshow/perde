"""Perde: YouTube videosunu kendi oynatıcısında açar; istenirse bu bilgisayara indirir.
Yalnızca bu bilgisayardan erişilir (127.0.0.1)."""
import json, os, queue, re, shutil, sys, threading, time, urllib.error, urllib.request, webbrowser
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
streams, opening = {}, {}     # doğrudan izlenen videolar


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
    return 'Video alınamadı. Guncelle dosyasını çalıştırıp yeniden dene. Ayrıntı: ' + text[:200]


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


def clean_vtt(data):
    """Otomatik altyazıyı sola yapıştıran konum ayarlarını atar."""
    return re.sub(rb'(?m)^([\d:.]+ --> [\d:.]+)[^\r\n]*', rb'\1', data)


NOT_YET = 'Canlı yayın sürerken açılamaz. Bitince yeniden dene.'
LIVE = ('is_live', 'is_upcoming', 'post_live')


# ---------- doğrudan izleme ----------
def choose(formats):
    """Tarayıcının parça parça oynatabildiği görüntüler (kaliteye göre) ve en uygun ses."""
    video, sound = {}, []
    for f in formats:
        if f.get('protocol') != 'https' or not f.get('url') or not f.get('filesize'):
            continue
        codec = f.get('vcodec') or 'none'
        if f.get('container') == 'mp4_dash' and codec.startswith(('avc1', 'av01')) and f.get('dynamic_range') in (None, 'SDR'):
            note = re.match(r'(\d+)p', f.get('format_note') or '')
            label = int(note[1]) if note else min(f.get('width') or 0, f.get('height') or 0)
            best = video.get(label)
            rank = (codec.startswith('avc1'), f.get('tbr') or 0)
            if label and (not best or rank > best[0]):
                video[label] = (rank, f)
        elif f.get('container') == 'm4a_dash' and (f.get('acodec') or '').startswith('mp4a.40.2'):
            sound.append(f)
    audio = max(sound, default=None, key=lambda f: (
        f.get('language_preference') or -1, (f.get('audio_channels') or 2) <= 2, 'drc' not in f['format_id'], f.get('tbr') or 0))
    return {k: f for k, (_, f) in sorted(video.items())}, audio


def resolve(vid, old=None):
    """Video bilgisini ve akış adreslerini alır. Adresler birkaç saat sonra eskir."""
    with lock:
        gate = opening.setdefault(vid, threading.Lock())
    with gate:
        item = streams.get(vid)
        if item and item is not old and time.time() - item['at'] < 3 * 3600:
            return item
        options = {'quiet': True, 'no_warnings': True, 'logger': Quiet(), 'noplaylist': True,
                   'js_runtimes': {'node': {}, 'deno': {}}, 'socket_timeout': 20}
        with yt_dlp.YoutubeDL(options) as y:
            info = y.extract_info('https://www.youtube.com/watch?v=' + vid, download=False)
        if info.get('live_status') in LIVE:
            raise Problem(NOT_YET)
        video, audio = choose(info.get('formats') or [])
        item = {'at': time.time(), 'title': info.get('title') or vid, 'channel': info.get('channel') or '',
                'dur': info.get('duration') or 0, 'video': video, 'audio': audio, 'subs': pick_subs(info)}
        with lock:
            streams[vid] = item
            for key in sorted(streams, key=lambda k: streams[k]['at'])[:-20]:
                del streams[key]
        return item


def describe(vid):
    item = resolve(vid)
    if not item['video'] or not item['audio']:
        return {'download': True}
    return {'id': vid, 'title': item['title'], 'channel': item['channel'], 'dur': item['dur'],
            'video': [{'q': q, 'codec': f['vcodec']} for q, f in item['video'].items()],
            'audio': item['audio']['acodec'],
            'subs': list(item['subs']), 'auto': [k for k, (_, auto) in item['subs'].items() if auto]}


def read_part(vid, kind, first, last):
    item = resolve(vid)
    for attempt in range(2):
        f = item['audio'] if kind == 'a' else item['video'].get(int(kind))
        if not f:
            return None, 0
        last = min(last, f['filesize'] - 1)
        headers = {**(f.get('http_headers') or {}), 'Range': f'bytes={first}-{last}'}
        try:
            with urllib.request.urlopen(urllib.request.Request(f['url'], headers=headers), timeout=20) as r:
                return r.read(), f['filesize']
        except urllib.error.HTTPError as err:
            if err.code not in (403, 404, 410) or attempt:
                raise
            item = resolve(vid, old=item)      # adres eskimiş, yenisini al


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
            if info.get('live_status') in LIVE:
                raise Problem(NOT_YET)
            parts = info.get('requested_formats') or [info]
            job['_total'] = sum(f.get('filesize') or f.get('filesize_approx') or 0 for f in parts)
            if job['_total'] * 2 + 500_000_000 > shutil.disk_usage(HERE).free:
                raise Problem('Diskte bu video için yeterli yer yok.')

            def grab(url, name):
                try:
                    with y.urlopen(url) as r:
                        data = r.read()
                    if name.endswith('.vtt'):
                        data = clean_vtt(data)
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
        if m := re.fullmatch(r'/akis/([\w-]{11})/(a|\d{2,4}|tr\.vtt|en\.vtt)', path, re.ASCII):
            return self.stream(m[1], m[2])
        self.reply(404, b'')

    def stream(self, vid, kind):
        if vid not in streams:                 # önce /api/open ile açılmış olmalı
            return self.reply(404, b'')
        try:
            if kind.endswith('.vtt'):
                found = resolve(vid)['subs'].get(kind[:2])
                if not found:
                    return self.reply(404, b'')
                with urllib.request.urlopen(found[0], timeout=20) as r:
                    return self.reply(200, clean_vtt(r.read()), 'text/vtt; charset=utf-8')
            m = re.fullmatch(r'bytes=(\d+)-(\d+)', self.headers.get('Range') or '')
            if not m or not 0 <= int(m[2]) - int(m[1]) < 64_000_000:
                return self.reply(416, b'')
            data, size = read_part(vid, kind, int(m[1]), int(m[2]))
        except Exception as err:
            return self.reply(502, explain(err).encode())
        if data is None:
            return self.reply(404, b'')
        self.send_response(206)
        self.send_header('Content-Type', 'audio/mp4' if kind == 'a' else 'video/mp4')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Content-Range', f'bytes {m[1]}-{int(m[1]) + len(data) - 1}/{size}')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(data)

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
        if not (action or self.path == '/api/open') or not isinstance(vid, str) or not ID.fullmatch(vid):
            return self.json({'error': 'Geçersiz istek.'}, 400)
        if self.path == '/api/open':
            try:
                return self.json(describe(vid))
            except Exception as err:
                return self.json({'error': explain(err)}, 502)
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
