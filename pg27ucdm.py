#!/usr/bin/python3
"""Восстановление двух ASUS PG27UCDM по USB-C на MacBook Pro M4 Pro.

status  Показать состояние видеоканалов и максимальную частоту из EDID.
fix     Один раз устранить сбой, если первый экран занял оба канала.
watch   Проверять подключение каждые 3 секунды до Ctrl+C.
reset   После остановки watch вернуть исходный EDID.

Изменение временное, только в памяти macOS. Остановка watch не отменяет
уже применённое ограничение. Скрипт не меняет прошивку или автозапуск.
"""
import argparse
import fcntl
import signal
import zlib
import ctypes as ct
import plistlib
import subprocess
import sys
import time
from contextlib import contextmanager
from typing import NamedTuple

# Exact USB-C DisplayID Type I records from these panels. Never synthesize a timing.
KEEP = bytes.fromhex('d24f0104ff0e9f002f801f006f08370002000400'
                     'ceac0104ff0e9f002f801f006f087e0002000400')
HIGH = bytes.fromhex('f77e0304ff0edf002f801f006f08bc0002000400')
MODEL = 'PG27UCDM'


def validate(data):
    if (len(data) != 384 or data[:12] != bytes.fromhex('00ffffffffffff0006b3f527')
            or data[18:20] != b'\x01\x04' or data[126] != 2
            or data[90:108] != b'\0\0\0\xfc\0PG27UCDM\n    '
            or data[72:78] != bytes.fromhex('000000fd0c30')
            or data[128:132] != bytes.fromhex('020342f1')
            or data[166:173] != bytes.fromhex('741a0000030330')
            or data[181] & 3 or data[256:263] != bytes.fromhex('70127903000301')
            or data[264:304] != KEEP or any(data[324:382])):
        raise ValueError('Неизвестный профиль USB-C. Изменения не применены.')
    if sum(data[257:383]) % 256 or any(sum(data[i:i+128]) % 256 for i in (0, 128, 256)):
        raise ValueError('Неверная контрольная сумма EDID.')
    fields = (data[78], data[81], data[173], data[180], data[263], data[304:324])
    if fields == (240, 255, 240, 240, 60, HIGH):
        return 'factory'
    if fields == (120, 120, 120, 120, 40, bytes(20)):
        return 'limited'
    raise ValueError('Незнакомые частоты или сторонняя подмена EDID.')


def limit_edid(data):
    if validate(data) == 'limited':
        return data
    result = bytearray(data)
    # Range descriptor, max pixel clock in units of 10 MHz, FreeSync v1/v3 maxima.
    for offset in (78, 81, 173, 180):
        result[offset] = 120
    result[263] = 40
    result[304:324] = bytes(20)
    return checked(result)


def original_edid(data):
    if validate(data) == 'factory':
        return data
    result = bytearray(data)
    result[78] = result[173] = result[180] = 240
    result[81] = 255
    result[263] = 60
    result[304:324] = HIGH
    return checked(result)


def checked(result):
    result[382] = -sum(result[257:382]) % 256
    for i in (0, 128, 256):
        result[i+127] = -sum(result[i:i+127]) % 256
    validate(result)
    return bytes(result)


def known_panel(data):
    # Match both measured revisions, omitting serial numbers, date and base checksum.
    try:
        template = bytearray(limit_edid(data))
    except ValueError:
        return False
    template[12:18] = bytes(6)
    template[108:126] = bytes(18)
    template[127] = 0
    return zlib.crc32(template) == 0xf63de762


def registry(name):
    raw = subprocess.check_output(['/usr/sbin/ioreg', '-a', '-r', '-c', name, '-d', '1', '-l'],
                                  timeout=5)
    return plistlib.loads(raw) if raw.strip() else []


def function(lib, name, result, *arguments):
    f = getattr(lib, name)
    f.restype, f.argtypes = result, arguments
    return f


# Apple silicon IOKit userspace interface. A mode of zero restores the physical EDID.
class AV:
    def __init__(self):
        io = ct.CDLL('/System/Library/Frameworks/IOKit.framework/IOKit')
        cf = ct.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
        ptr, u32, size = ct.c_void_p, ct.c_uint32, ct.c_long
        self.match = function(io, 'IOServiceMatching', ptr, ct.c_char_p)
        self.services = function(io, 'IOServiceGetMatchingServices', u32, u32, ptr, ct.POINTER(u32))
        self.next = function(io, 'IOIteratorNext', u32, u32)
        self.drop = function(io, 'IOObjectRelease', u32, u32)
        self.entry_id = function(io, 'IORegistryEntryGetRegistryEntryID', u32, u32, ct.POINTER(ct.c_uint64))
        self.create = function(io, 'IOAVServiceCreateWithService', ptr, ptr, u32)
        self.copy = function(io, 'IOAVServiceCopyEDID', u32, ptr, ct.POINTER(ptr))
        self.virtual = function(io, 'IOAVServiceSetVirtualEDIDMode', u32, ptr, u32, ptr)
        self.release = function(cf, 'CFRelease', None, ptr)
        self.data = function(cf, 'CFDataCreate', ptr, ptr, ct.c_char_p, size)
        self.length = function(cf, 'CFDataGetLength', size, ptr)
        self.buffer = function(cf, 'CFDataGetBytePtr', ptr, ptr)

    @contextmanager
    def screens(self):
        external = {item['IORegistryEntryID'] for item in registry('DCPAVServiceProxy')
                    if item.get('Location') == 'External'}
        handles = []
        it = ct.c_uint32()
        if self.services(0, self.match(b'DCPAVServiceProxy'), ct.byref(it)):
            raise RuntimeError('Ошибка перечисления дисплеев IOKit.')
        try:
            while True:
                entry = self.next(it)
                if not entry:
                    break
                try:
                    key = ct.c_uint64()
                    if self.entry_id(entry, ct.byref(key)) or key.value not in external:
                        continue
                    av = self.create(None, entry)
                    if av:
                        handles.append(av)
                finally:
                    self.drop(entry)
            yield [(av, self.read(av)) for av in handles]
        finally:
            self.drop(it)
            for av in handles:
                self.release(av)

    def read(self, av):
        ref = ct.c_void_p()
        if self.copy(av, ct.byref(ref)) or not ref.value:
            raise RuntimeError('Не удалось прочитать EDID из IOKit.')
        try:
            return ct.string_at(self.buffer(ref), self.length(ref))
        finally:
            self.release(ref)

    def set(self, av, data):
        ref = self.data(None, data, len(data)) if data is not None else None
        if data is not None and not ref:
            raise RuntimeError('CFDataCreate не удалось.')
        try:
            rc = self.virtual(av, int(data is not None), ref)
            if rc:
                raise RuntimeError(f'IOAVServiceSetVirtualEDIDMode: 0x{rc:08x}')
        finally:
            if ref:
                self.release(ref)


class State(NamedTuple):
    ports: tuple
    active: int
    pipes: tuple
    pending: int
    hubs: int

    @property
    def stuck(self):
        return (len(self.ports) == self.hubs == 2 and self.active == self.pending == 1
                and self.pipes == ((0, 1),))

    @property
    def healthy(self):
        return (len(self.ports) == self.hubs == self.active == 2 and self.pending == 0
                and self.pipes == ((0,), (1,)))


def snapshot():
    ports = [p for p in registry('IOPortTransportStateDisplayPort')
             if p.get('ParentPortTypeDescription') == 'USB-C'
             and p.get('HPD_StateDescription') == 'High']
    hubs = sum(d.get('idVendor') == 0x0b05 and d.get('idProduct') == 0x1bfd
               for d in registry('IOUSBHostDevice'))
    manager, = registry('AppleDisplayConnectionManager')
    crossbar, = registry('AppleT603XDisplayCrossbar')
    pipes = sorted(tuple(sorted(m['PipeIDs'])) for m in manager['ConnectionMapping']
                   if m.get('ProductName') == MODEL and 'PipeIDs' in m)
    return State(tuple(sorted(p['IORegistryEntryID'] for p in ports)),
                 sum(bool(p.get('Active') and p.get('LaneCount')) for p in ports),
                 tuple(pipes), len(crossbar['pending-dfps']), hubs)


class RollbackError(Exception):
    """The watcher must stop if restoration could not be confirmed."""


def attempt(change, verify, original):
    candidate = limit_edid(original)
    if candidate == original:
        raise ValueError('Этот экран уже ограничен. Повторное применение пропущено.')
    try:
        change(candidate)
        if not verify():
            raise RuntimeError('Второй канал не заработал.')
    except BaseException:
        try:
            change(None)
        except Exception as error:
            raise RollbackError(f'Не удалось подтвердить откат: {error}') from error
        raise


def effective(api):
    with api.screens() as screens:
        return [data for _, data in screens]


def wait_for(predicate, seconds=14):
    deadline = time.monotonic() + seconds
    previous = False
    while True:
        try:
            current = predicate()
        except (ValueError, RuntimeError, OSError, subprocess.SubprocessError):
            current = False  # AV services can disappear during link training.
        if current and previous:
            return True
        previous = current
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.65)


def status(api):
    s = snapshot()
    print(f'USB-C с сигналом: {len(s.ports)}, активны: {s.active}, ASUS USB: {s.hubs}, '
          f'каналы: {s.pipes}, ожидают: {s.pending}.')
    for data in effective(api):
        if data[8:12] == bytes.fromhex('06b3f527'):
            print(MODEL, 'временный EDID' if validate(data) == 'limited' else 'штатный EDID',
                  f'до {data[78]} Гц')
    return s


def restored(screens, original, candidate):
    return original in screens and candidate not in screens


def restore(api, av, original, candidate):
    def confirmed():
        return restored(effective(api), original, candidate)

    try:
        api.set(av, None)
    except RuntimeError:
        pass
    if wait_for(confirmed, 4):
        return
    # Mode changes may replace the AV proxy. Never reset a different screen.
    with api.screens() as current:
        matches = [handle for handle, data in current if data == candidate]
        if len(matches) == 1:
            api.set(matches[0], None)
    if not wait_for(confirmed, 8):
        raise RuntimeError('Откат не подтверждён. Отключи оба USB-C и подключи заново.')


def fix(api, expected):
    if expected.healthy:
        print('Оба дисплея уже работают.')
        return
    if not expected.stuck or snapshot() != expected:
        raise RuntimeError('Нет стабильного сбоя с двумя PG27UCDM. Применение пропущено.')
    with api.screens() as screens:
        if len(screens) != 1:
            raise RuntimeError('Ожидался один доступный внешний дисплей.')
        av, original = screens[0]
        if not known_panel(original):
            raise ValueError('Версия EDID отличается от проверенных мониторов.')
        ports = registry('IOPortTransportStateDisplayPort')
        if not any(p.get('EDID') == original and p['IORegistryEntryID'] in expected.ports
                   and p.get('Active') for p in ports):
            raise RuntimeError('Не удалось сопоставить видеовход и экран.')
        candidate = limit_edid(original)

        def ready():
            s = snapshot()
            return s.ports == expected.ports and s.healthy and candidate in effective(api)

        def change(data):
            if data is not None:
                api.set(av, data)
            else:
                restore(api, av, original, candidate)

        print('Временно ограничиваю EDID активного ASUS до 120 Гц…', flush=True)
        attempt(change, lambda: wait_for(ready), original)
    print('Видеоканалы разделены, оба монитора активны.', flush=True)


def reset(api):
    with api.screens() as screens:
        matches = [(av, d) for av, d in screens if known_panel(d) and validate(d) == 'limited']
        if not matches:
            print('Нет активного ограничения этого скрипта.')
            return
        if len(matches) != 1:
            raise RuntimeError('Несколько совпадений. Подключи мониторы по одному для сброса.')
        av, data = matches[0]
        restore(api, av, original_edid(data), data)
        print('Исходный EDID восстановлен.')


def pending_pair(ports):
    high = [p for p in ports if p.get('ParentPortTypeDescription') == 'USB-C'
            and p.get('HPD_StateDescription') == 'High']
    if len(high) != 2:
        return None
    active = [p for p in high if p.get('Active')]
    if len(active) == 1 and active[0].get('ProductName') == MODEL and active[0].get('LaneCount'):
        return tuple(sorted(p['IORegistryEntryID'] for p in high))
    return None


class Watcher:
    """Only one attempt per attachment, even if reinitialization fails."""
    def __init__(self):
        self.current = self.tried = None
        self.since = 0

    def due(self, pair, now):
        if pair != self.current:
            self.current, self.since = pair, now
        if not pair or pair == self.tried or now - self.since < 2:
            return False
        return True

    def poll(self, api, pair, now):
        if self.due(pair, now):
            s = snapshot()
            if s.ports == pair and s.stuck:
                self.tried = pair
                fix(api, s)


def watch(api):
    print('Наблюдаю за двумя ASUS. Ctrl+C остановит проверку, reset отменит ограничение.', flush=True)
    watcher = Watcher()
    while True:
        try:
            pair = pending_pair(registry('IOPortTransportStateDisplayPort'))
            watcher.poll(api, pair, time.monotonic())
        except (RuntimeError, ValueError, subprocess.SubprocessError) as error:
            print(error, file=sys.stderr)
        time.sleep(3)


def stop(signum, frame):
    raise KeyboardInterrupt


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('action', nargs='?', choices=['status', 'fix', 'watch', 'reset'], default='status')
    action = parser.parse_args().action
    api = AV()
    if action == 'status':
        status(api)
        return
    with open(__file__, 'rb') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('Уже запущен экземпляр скрипта. Сначала останови его через Ctrl+C.')
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGHUP, stop)
        if action == 'watch':
            watch(api)
        elif action == 'reset':
            reset(api)
        else:
            s = status(api)
            time.sleep(1)
            fix(api, s)
        status(api)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except (ValueError, RuntimeError, RollbackError, OSError, AttributeError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
