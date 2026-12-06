"""Install bundled, hash-verified Windows Pillow wheels without network access."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import sysconfig

SMOKE = '''from PIL import Image, ImageDraw, ImageFont, __version__
from io import BytesIO
version = tuple(int(x) for x in __version__.split('.')[:2])
assert (10, 1) <= version < (13, 0), "Unsupported Pillow version"
im = Image.new("RGB", (64, 32), "black")
ImageDraw.Draw(im).text((1, 1), "SPY", font=ImageFont.load_default(size=14), fill="white")
data = BytesIO(); im.save(data, format="PNG"); data.seek(0)
assert Image.open(data).size == (64, 32)
print("Pillow " + __version__ + ": chart image/font/PNG check passed")
'''

def wheel_name(version, platform, implementation, free_threaded=False):
    if implementation != 'cpython' or platform != 'win-amd64' or version[0] != 3 or not 10 <= version[1] <= 14:
        raise RuntimeError('Bundled installer supports 64-bit Windows CPython 3.10-3.14. '
                           'Detected %s %s %s. Keep the prior environment; send this message for a matching package.'
                           % (implementation, platform, '.'.join(map(str, version))))
    tag = 'cp%d%d' % tuple(version[:2])
    if free_threaded and version[1] < 13:
        raise RuntimeError('Unsupported free-threaded Python version')
    return 'pillow-12.1.1-%s-%s%s-win_amd64.whl' % (tag, tag, 't' if free_threaded else '')

def verify_wheel(directory, name):
    entries = json.loads((directory / 'SHA256.json').read_text(encoding='utf-8'))
    matches = [row for row in entries if row['filename'] == name]
    if len(matches) != 1 or Path(name).name != name:
        raise RuntimeError('Offline wheel manifest is missing or ambiguous. Extract the entire updated V11 ZIP.')
    path = directory / name
    data = path.read_bytes()
    if len(data) != matches[0]['size'] or hashlib.sha256(data).hexdigest() != matches[0]['sha256']:
        raise RuntimeError('Bundled Pillow checksum failed. Download and extract the updated ZIP again.')
    return path

def pip_command(path):
    return [sys.executable, '-m', 'pip', '--isolated', '--disable-pip-version-check',
            'install', '--no-index', '--no-deps', '--only-binary=:all:', '--no-cache-dir', str(path)]

def main():
    print('Checking chart renderer in: ' + sys.executable, flush=True)
    check = subprocess.run([sys.executable, '-c', SMOKE], capture_output=True, text=True)
    if check.returncode == 0:
        print(check.stdout.strip())
        return 0
    name = wheel_name(sys.version_info[:2], sysconfig.get_platform(), sys.implementation.name,
                      bool(sysconfig.get_config_var('Py_GIL_DISABLED')))
    path = verify_wheel(Path(__file__).resolve().parent / 'offline-wheels', name)
    print('Installing verified bundled ' + name + ' (no Internet download).', flush=True)
    result = subprocess.run(pip_command(path))
    if result.returncode:
        print('Offline installation did not complete. Do not delete your Python environment. '
              'Keep this window open and share the error above.', file=sys.stderr)
        return result.returncode
    return subprocess.run([sys.executable, '-c', SMOKE]).returncode

if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        print('Pillow setup: ' + str(exc), file=sys.stderr)
        raise SystemExit(1)
