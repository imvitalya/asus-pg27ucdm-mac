"""No display writes. The synthetic EDID has no device serial number."""
import unittest
from unittest.mock import Mock, patch

import pg27ucdm as pg


def seal(raw):
    raw[382] = -sum(raw[257:382]) % 256
    for start in (0, 128, 256):
        raw[start+127] = -sum(raw[start:start+127]) % 256
    return bytes(raw)


def panel():
    raw = bytearray(384)
    raw[:12] = bytes.fromhex('00ffffffffffff0006b3f527')
    raw[18:20] = bytes((1, 4))
    raw[20:72] = bytes.fromhex(
        'b53b21783b80f5af4e40b7250f5054254a008140818081c0a940d1c0010101010101'
        '4dd000a0f0703e80302035004e4d2100001a')
    raw[72:90] = bytes.fromhex('000000fd0c30f0ffffff010a202020202020')
    raw[90:108] = b'\0\0\0\xfc\0PG27UCDM\n    '
    raw[126] = 2
    raw[128:194] = bytes.fromhex(
        '020342f155606175765d5e5f010302121113042021221f103f402309070783010000'
        'e305c301741a0000030330f000a08b014d01f0000000000000e60605018b4d01')
    raw[194:230] = bytes.fromhex(
        '6fc200a0a0a05550302035004e4d2100001a565e00a0a0a02950302035004e4d2100001a')
    raw[256:324] = bytes.fromhex(
        '701279030003013c'
        'd24f0104ff0e9f002f801f006f08370002000400'
        'ceac0104ff0e9f002f801f006f087e0002000400'
        'f77e0304ff0edf002f801f006f08bc0002000400')
    return seal(raw)


class Profile(unittest.TestCase):
    def test_preserve_identity_hdr_and_120_timing(self):
        src = panel()
        out = pg.limit_edid(src)
        self.assertEqual(len(out), 384)
        self.assertEqual(out[:72], src[:72])
        self.assertEqual(out[90:127], src[90:127])
        self.assertEqual(out[186:255], src[186:255])
        self.assertEqual(out[264:304], src[264:304])
        self.assertNotIn(src[304:324], out)
        self.assertEqual(out[263], 40)
        self.assertEqual([out[i] for i in (78, 173, 180)], [120]*3)
        self.assertEqual(sum(out[257:262+out[258]]) % 256, 0)
        for offset in (0,128,256):
            self.assertEqual(sum(out[offset:offset+128]) % 256, 0)
        self.assertEqual(pg.limit_edid(out), out)

    def test_known_panel_excludes_identity_but_not_other_capabilities(self):
        data = bytearray(panel())
        self.assertTrue(pg.known_panel(data))
        data[113:124] = b'EXAMPLE5678'
        self.assertTrue(pg.known_panel(pg.limit_edid(seal(data))))
        data[188] ^= 1
        self.assertFalse(pg.known_panel(seal(data)))

    def test_refuse_unrecognized_or_damaged_data(self):
        src = panel()
        for corrupt in (src[:256], src[:100]+bytes([255])+src[101:]):
            with self.assertRaises(ValueError):
                pg.limit_edid(corrupt)
        for index in (8, 96, 166, 263, 285, 308, 354):
            bad = bytearray(src)
            bad[index] ^= 1
            with self.subTest(index=index), self.assertRaises(ValueError):
                pg.limit_edid(seal(bad))



class Recovery(unittest.TestCase):
    def test_only_the_stuck_pair_is_eligible(self):
        bad = pg.State((1, 2), 1, ((0, 1),), 1, 2)
        self.assertTrue(bad.stuck)
        for k, v in [('ports', (1,)), ('active', 2), ('pipes', ((0,),)),
                     ('pending', 0), ('hubs', 1)]:
            self.assertFalse(bad._replace(**{k: v}).stuck)
        both = pg.State((1, 2), 2, ((0,), (1,)), 0, 2)
        self.assertTrue(both.healthy)
        self.assertFalse(both.stuck)
        self.assertFalse(both._replace(active=1).healthy)

    def test_success_retains_override(self):
        change = Mock()
        pg.attempt(change, lambda: True, panel())
        change.assert_called_once_with(pg.limit_edid(panel()))

    def test_timeout_interrupt_and_read_failure_revert(self):
        for result in (False, RuntimeError(), KeyboardInterrupt()):
            change = Mock()
            verify = Mock(side_effect=[result])
            with self.assertRaises((RuntimeError, KeyboardInterrupt)):
                pg.attempt(change, verify, panel())
            self.assertEqual([c.args[0] for c in change.call_args_list],
                             [pg.limit_edid(panel()), None])

    def test_disconnected_and_working_screens_are_untouched(self):
        state = pg.State((1, 2), 2, ((0,), (1,)), 0, 2)
        api = Mock()
        with patch('builtins.print'):
            pg.fix(api, state)
        with self.assertRaises(RuntimeError):
            pg.fix(api, state._replace(ports=(1,),active=1))
        api.screens.assert_not_called()

    def test_simulated_hotplug_releases_peer_pipe_and_resets(self):
        from contextlib import nullcontext
        a = panel()
        b = bytearray(a)
        b[16] = 30
        b = seal(b)
        screen = {1: a}
        api = Mock()
        api.screens.side_effect = lambda: nullcontext(list(screen.items()))

        def set_edid(av, data):
            screen[av] = a if data is None else data
            screen[2] = b

        api.set.side_effect = set_edid
        blocked = pg.State((1, 2), 1, ((0, 1),), 1, 2)
        ok = pg.State((1, 2), 2, ((0,), (1,)), 0, 2)
        port = {'IORegistryEntryID': 1, 'Active': True, 'EDID': a}
        with patch('pg27ucdm.snapshot', side_effect=[blocked, blocked, ok, ok]), \
             patch('pg27ucdm.registry', return_value=[port]), patch('pg27ucdm.time.sleep'), \
             patch('builtins.print'):
            w = pg.Watcher()
            for t in (10, 13, 16):
                w.poll(api, (1, 2), t)
            self.assertEqual(screen, {1: pg.limit_edid(a), 2:b})
            pg.reset(api)
        self.assertEqual(screen, {1: a, 2:b})
        self.assertEqual(api.set.call_count, 2)

    def test_bad_profile_is_not_applied(self):
        change = Mock()
        with self.assertRaises(ValueError):
            pg.attempt(change, lambda: True, bytes(384))
        change.assert_not_called()



class Monitoring(unittest.TestCase):
    def test_watch_debounces_and_retries_only_for_new_connection(self):
        w = pg.Watcher()
        self.assertFalse(w.due((1, 2), 10))
        self.assertFalse(w.due((1, 2), 11))
        self.assertTrue(w.due((1, 2), 13))
        w.tried = (1, 2)
        self.assertFalse(w.due(None, 17))
        self.assertFalse(w.due((1, 2), 21))
        self.assertFalse(w.due((1, 2), 51))
        self.assertFalse(w.due((1, 3), 52))
        self.assertTrue(w.due((1, 3), 55))

    def test_watch_waits_for_usb_hub_before_counting_attempt(self):
        w = pg.Watcher()
        problem = pg.State((1, 2), 1, ((0, 1),), 1, 2)
        with patch('pg27ucdm.snapshot', side_effect=[problem._replace(hubs=1),problem]), \
             patch('pg27ucdm.fix') as fix:
            for now in (10, 13, 16, 19):
                w.poll(None, (1, 2), now)
            fix.assert_called_once_with(None, problem)

    def test_rollback_failure_stops_watcher(self):
        change = Mock(side_effect=[None, RuntimeError('lost service')])
        with self.assertRaises(pg.RollbackError):
            pg.attempt(change, Mock(side_effect=KeyboardInterrupt), panel())

    def test_watch_ignores_healthy_single_and_hdmi(self):
        a = dict(ParentPortTypeDescription='USB-C', HPD_StateDescription='High',
                 IORegistryEntryID=1, Active=True, LaneCount=4, ProductName='PG27UCDM')
        b = dict(a, IORegistryEntryID=2)
        wait = dict(b, Active=False, LaneCount=0)
        for items in ([a], [a,b], [a,dict(wait, HPD_StateDescription='Low')],
                      [a,dict(wait, ParentPortTypeDescription='HDMI')],
                      [dict(a, ProductName='Other'),wait]):
            self.assertIsNone(pg.pending_pair(items))
        self.assertEqual(pg.pending_pair([wait,a]), (1,2))

    def test_verification_waits_for_two_consecutive_good_samples(self):
        predicate = Mock(side_effect=[True, False, True, RuntimeError(), True, True])
        with patch('pg27ucdm.time.sleep') as sleep:
            self.assertTrue(pg.wait_for(predicate))
            self.assertEqual(predicate.call_count, 6)
            self.assertGreaterEqual(sleep.call_count, 5)

    def test_factory_match_must_not_mask_a_remaining_override(self):
        data = panel()
        limited = pg.limit_edid(data)
        self.assertFalse(pg.restored([data,limited], data, limited))
        self.assertFalse(pg.restored([], data, limited))
        self.assertTrue(pg.restored([data], data, limited))

    def test_factory_reconstruction_preserves_individual_identifiers(self):
        data = bytearray(panel())
        data[12:18] = bytes(range(6))
        data[113:124] = b'EXAMPLE1234'
        data = seal(data)
        self.assertEqual(pg.original_edid(pg.limit_edid(data)), data)

    def test_restore_uses_fresh_handle_when_stale_handle_claims_success(self):
        from contextlib import nullcontext
        data = panel()
        limited = pg.limit_edid(data)
        api = Mock()
        api.screens.return_value = nullcontext([(2, limited), (3, data)])
        with patch('pg27ucdm.wait_for', side_effect=[False, True]):
            pg.restore(api, 1, data, limited)
        self.assertEqual([c.args for c in api.set.call_args_list], [(1,None), (2,None)])


if __name__ == '__main__':
    unittest.main()
