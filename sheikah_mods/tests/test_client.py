from io import BytesIO
from pathlib import Path
import sys
import tempfile
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from ui_support import client, core, dialog_style, make_root, sample_plan, window


def run_inline(root, work, text, progress=None):
    root._sheikah_pending = True
    try:
        return work(progress) if progress else work()
    finally:
        root._sheikah_pending = False


class LaunchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.game = temp.name
        self.exe = Path(self.game, core.GAME_EXE)
        self.exe.write_bytes(b'test')
        self.args = [str(self.exe), '/dev_server_ip', core.HOST, '/dev_server_port', '1757']
        Path(self.game, 'Mods').mkdir()
        self.root = SimpleNamespace(_print=Mock(), v_exe=SimpleNamespace(get=lambda: str(self.exe)))
        self.plan = sample_plan(self.game)
        for p in (patch.object(client, '_app', return_value=self.root),
                  patch.object(client.runtime, 'game_running', return_value=False),
                  patch.object(client, '_switch_profile'),
                  patch.object(core, '_deferred', {})):
            p.start()
            self.addCleanup(p.stop)

    def test_skipped_startup_changes_do_not_prompt_again_at_launch(self):
        with patch.object(window, 'ask_updates', return_value=False) as ask:
            client._checked(self.root, self.plan, None, prompt=True, force=False)
            with patch.object(window, 'wait_for'), \
                    patch.object(window, 'run_waiting', return_value=self.plan):
                client.before_launch(self.args)
        ask.assert_called_once()
        self.assertFalse(self.root._sheikah_launching)

    def test_manual_check_can_reconsider_skipped_changes(self):
        core.defer(self.plan)
        with patch.object(window, 'ask_updates', return_value=False) as ask:
            client._checked(self.root, self.plan, None, prompt=True, force=True)
        ask.assert_called_once()

    def test_launch_waits_for_startup_update_before_its_check(self):
        self.root._sheikah_pending = True

        def wait(root, ready, text):
            self.assertFalse(ready())
            root._sheikah_pending = False
            self.assertTrue(ready())

        ready_plan = core.Plan(self.game, (), (), (), b'', {})
        with patch.object(window, 'wait_for', side_effect=wait) as waiting, \
                patch.object(window, 'run_waiting', return_value=ready_plan):
            client.before_launch(self.args)
        waiting.assert_called_once()

    def test_cancelling_check_stops_launch(self):
        with patch.object(window, 'wait_for'), \
                patch.object(window, 'run_waiting', side_effect=core.Cancelled('Launch cancelled')), \
                patch.object(client.messagebox, 'showerror'):
            with self.assertRaises(core.Cancelled):
                client.before_launch(self.args)
        self.assertFalse(self.root._sheikah_launching)

    def test_check_error_releases_busy_state_and_uses_installed_files(self):
        self.root._sheikah_pending = True
        client._checked(self.root, None, core.Error('offline'), True, False)
        self.assertFalse(self.root._sheikah_pending)
        with patch.object(window, 'wait_for'), \
                patch.object(window, 'run_waiting', side_effect=core.Error('offline')):
            client.before_launch(self.args)

    def test_game_path_change_discards_old_check(self):
        self.root.v_exe = SimpleNamespace(get=lambda: '')
        with patch.object(window, 'ask_updates') as ask:
            client._checked(self.root, self.plan, None, True, False)
        ask.assert_not_called()
        self.assertFalse(self.root._sheikah_pending)


class RoutedLaunchTests(unittest.TestCase):
    def setUp(self):
        import hashlib
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.game = temp.name
        self.mods = Path(self.game, 'Mods')
        self.mods.mkdir()
        self.exe = Path(self.game, core.GAME_EXE)
        self.exe.write_bytes(b'test')
        self.root = SimpleNamespace(_print=Mock())
        self.mod = core.Mod('A.dll', hashlib.sha256(b'sheikah').hexdigest().upper(), 'https://' + core.HOST + '/A.dll')
        self.sheikah = [str(self.exe), '/dev_server_ip', core.HOST]
        self.other = [str(self.exe), '/dev_server_ip', 'other.test', '/dev_server_port', '2000']
        core.install(core.inspect(self.game, (self.mod,)), lambda url, limit: b'sheikah', running=lambda _: False)
        for p in (patch.object(client, '_app', return_value=self.root),
                  patch.object(client.runtime, 'game_running', return_value=False),
                  patch.object(window, 'wait_for'),
                  patch.object(window, 'run_waiting', side_effect=run_inline),
                  patch.object(client.messagebox, 'showerror'),
                  patch.object(core, '_deferred', {})):
            p.start()
            self.addCleanup(p.stop)

    def test_other_server_and_main_menu_park_without_checking_for_updates(self):
        with patch.object(core.checks, 'get') as request, patch.object(window, 'ask_updates') as ask:
            client.before_launch(self.other)
            self.assertFalse((self.mods / 'A.dll').exists())
            self.assertTrue(client.switching.is_parked(self.game))
            client.before_launch([str(self.exe)])
        request.assert_not_called()
        ask.assert_not_called()

    def test_return_to_sheikah_restores_parked_mods(self):
        client.before_launch(self.other)
        with patch.object(core.checks, 'get', return_value=(self.mod,)):
            client.before_launch(self.sheikah)
        self.assertEqual((self.mods / 'A.dll').read_bytes(), b'sheikah')
        self.assertFalse(client.switching.is_parked(self.game))

    def test_declined_update_still_restores_installed_sheikah_mods(self):
        import hashlib
        client.before_launch(self.other)
        newer = core.Mod('A.dll', hashlib.sha256(b'new').hexdigest().upper(), self.mod.url)
        with patch.object(core.checks, 'get', return_value=(newer,)), \
                patch.object(window, 'ask_updates', return_value=False) as ask:
            client.before_launch(self.sheikah)
            client.before_launch(self.sheikah)
        ask.assert_called_once()
        self.assertEqual((self.mods / 'A.dll').read_bytes(), b'sheikah')

    def test_accepted_parked_update_loads_new_version_for_sheikah(self):
        import hashlib
        client.before_launch(self.other)
        newer = core.Mod('A.dll', hashlib.sha256(b'new').hexdigest().upper(), self.mod.url)
        with patch.object(core.checks, 'get', return_value=(newer,)), \
                patch.object(window, 'ask_updates', return_value=True), \
                patch.object(core, '_open_download', return_value=BytesIO(b'new')):
            client.before_launch(self.sheikah)
        self.assertEqual((self.mods / 'A.dll').read_bytes(), b'new')

    def test_offline_return_to_sheikah_restores_existing_mods(self):
        client.before_launch(self.other)
        with patch.object(core.checks, 'get', side_effect=core.Error('offline')):
            client.before_launch(self.sheikah)
        self.assertEqual((self.mods / 'A.dll').read_bytes(), b'sheikah')

    def test_failed_switch_stops_launch_and_preserves_files(self):
        with patch.object(client.switching, 'switch', side_effect=core.Error('locked')):
            with self.assertRaisesRegex(core.Error, 'locked'):
                client.before_launch(self.other)
        self.assertEqual((self.mods / 'A.dll').read_bytes(), b'sheikah')
        self.assertFalse(self.root._sheikah_launching)

    def test_running_game_blocks_new_launch_without_moving_files(self):
        with patch.object(client.runtime, 'game_running', return_value=True):
            with self.assertRaisesRegex(core.Error, 'Close A Township Tale'):
                client.before_launch(self.other)
        self.assertEqual((self.mods / 'A.dll').read_bytes(), b'sheikah')

    def _launcher(self, compare):
        class Launcher:
            def _reconcile_mods(launcher, host, exe, then=None, **options):
                compare(launcher, host, then, options)

        client._install_reconcile(Launcher)  # No busy control: leave older launchers alone.
        self.assertFalse(hasattr(Launcher._reconcile_mods, '_sheikah_pack_hook'))
        Launcher._set_sync_busy = lambda launcher, busy: launcher.busy.append(busy)
        client._install_reconcile(Launcher)
        hooked = Launcher._reconcile_mods
        client._install_reconcile(Launcher)
        self.assertIs(Launcher._reconcile_mods, hooked)
        launcher = Launcher()
        launcher.busy, launcher._print, launcher._rejoining = [], Mock(), True
        launcher.v_port = SimpleNamespace(get=lambda: self.port)
        self.port = '1757'
        client._app.return_value = launcher
        return launcher

    def test_launcher_compares_mods_after_the_pack_switch_and_checks_it_once(self):
        client.before_launch(self.other)
        seen = []

        def compare(launcher, host, then, options):
            seen.append(((self.mods / 'A.dll').exists(), options))
            # Stand in for a change the player chose in the launcher's comparison.
            (self.mods / 'A.dll').unlink()
            then(['installed'])

        launcher = self._launcher(compare)
        launched = Mock(side_effect=lambda installed: client.before_launch(self.sheikah))
        with patch.object(core.checks, 'get', return_value=(self.mod,)) as request, \
                patch.object(window, 'ask_updates') as ask:
            launcher._reconcile_mods(core.HOST, str(self.exe), launched, scene=0)
        self.assertEqual(seen, [(True, {'scene': 0})])
        launched.assert_called_once_with(['installed'])
        request.assert_called_once()
        ask.assert_not_called()
        self.assertFalse((self.mods / 'A.dll').exists())
        self.assertIsNone(launcher._sheikah_prepared)

    def test_launcher_compares_regular_mods_for_another_server(self):
        seen = []
        launcher = self._launcher(lambda *args: seen.append((self.mods / 'A.dll').exists()))
        self.port = '2000'
        launcher._reconcile_mods('other.test', str(self.exe))  # Sync Mods has no launch callback.
        self.assertEqual(seen, [False])

    def test_pack_switched_during_comparison_is_prepared_again(self):
        def compare(launcher, host, then, options):
            client.switching.switch(self.game, False, running=lambda _: False)
            then(None)

        launcher = self._launcher(compare)
        with patch.object(core.checks, 'get', return_value=(self.mod,)):
            launcher._reconcile_mods(core.HOST, str(self.exe), lambda installed: client.before_launch(self.sheikah))
        self.assertTrue((self.mods / 'A.dll').exists())

    def test_failed_preparation_releases_the_launcher_without_comparing(self):
        compare = Mock()
        launcher = self._launcher(compare)
        for error, line, tag in ((core.Error('locked'), 'Launch failed: locked', 'err'),
                                 (core.Cancelled('Launch cancelled.'), 'Launch stopped: Launch cancelled.', 'warn')):
            with self.subTest(line), patch.object(client.switching, 'route', side_effect=error):
                launcher._rejoining = True
                launcher._reconcile_mods(core.HOST, str(self.exe), Mock())
                launcher._print.assert_called_with(line, tag)
                self.assertFalse(launcher.busy[-1])
                self.assertFalse(launcher._rejoining)
        compare.assert_not_called()

    def test_port_typed_after_the_address_matches_its_pack(self):
        for typed, port, expected in (
                ('att.aservertown.fans:1757', '9', (core.HOST, 1757)), (' 10.0.0.1 ', '', ('10.0.0.1', 1757)),
                ('', '1800', ('127.0.0.1', 1800)), ('::1', '1757', ('::1', 1757)), ('[::1]:1800', '1', ('::1', 1800))):
            root = SimpleNamespace(v_ip=SimpleNamespace(get=lambda: typed), v_port=SimpleNamespace(get=lambda: port))
            with self.subTest(typed):
                self.assertEqual(client._launcher_target(root), expected)


class WindowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        make_root(self)
        style = dialog_style()
        style.__enter__()
        self.addCleanup(style.__exit__, None, None, None)

    def test_long_review_scrolls_and_decision_buttons_stay_visible(self):
        plan = sample_plan(self.temp.name)
        plan.changes *= 15
        dialog = window.ReviewDialog(self.root, plan, launching=True)
        self.addCleanup(dialog.destroy)
        dialog.geometry('600x500')
        dialog.update()
        self.assertTrue(dialog.apply_button.winfo_viewable())
        self.assertTrue(dialog.skip_button.winfo_viewable())
        self.assertGreater(dialog.list.inner.winfo_reqheight(), dialog.list.canvas.winfo_height())
        self.assertEqual(dialog.apply_button.cget('text'), 'Apply & launch')

    def test_focused_window_has_only_fixed_list_actions(self):
        dialog = window.SheikahWindow(self.root, self.temp.name, lambda: None, lambda: None)
        self.addCleanup(dialog.destroy)
        plan = sample_plan(self.temp.name)
        dialog.show(plan)
        dialog.update()
        self.assertEqual(dialog.check_button.cget('text'), 'Check now')
        self.assertEqual(dialog.apply_button.cget('state'), 'normal')
        dialog.show(plan, busy=True)
        self.assertEqual(dialog.apply_button.cget('state'), 'disabled')
        self.assertEqual(dialog.check_button.cget('state'), 'disabled')

    def test_cancelled_wait_keeps_operation_pending(self):
        import threading
        release = threading.Event()
        self.addCleanup(release.set)

        def cancel():
            dialog = self.root._sheikah_wait_dialog
            self.root.tk.call(dialog.protocol('WM_DELETE_WINDOW'))

        self.root.after(70, cancel)
        with self.assertRaises(core.Cancelled):
            window.run_waiting(self.root, lambda: release.wait(3), 'Updating...')
        self.assertTrue(self.root._sheikah_pending)
        release.set()
        window.wait_for(self.root, lambda: not self.root._sheikah_pending, 'Finishing...')

    def test_launcher_button_opens_mod_viewer_and_reuses_it(self):
        exe = Path(self.temp.name, core.GAME_EXE)
        exe.write_bytes(b'test')
        self.root.v_exe = tk.StringVar(master=self.root, value=str(exe))
        self.root._sheikah_plan = sample_plan(self.temp.name)
        self.root._sheikah_pending = True
        row = tk.Frame(self.root)
        row.pack()
        # Different icon spacing must not make the addon button disappear.
        tk.Button(row, text='🧪  Mods').pack(side='left')
        with patch.object(client, '_startup'), patch.object(client, 'check') as check:
            client._ensure_button(self.root)
            self.root.update_idletasks()
            button = self.root._sheikah_button
            client._ensure_button(self.root)
            self.assertIs(self.root._sheikah_button, button)
            self.assertEqual(button.winfo_manager(), 'pack')
            button.invoke()
            viewer = self.root._sheikah_window
            self.assertEqual(viewer.title(), 'Sheikah Mods')
            self.assertEqual(viewer.check_button.cget('state'), 'disabled')
            self.assertGreater(len(viewer.list.inner.winfo_children()), 0)
            button.invoke()
            self.assertIs(self.root._sheikah_window, viewer)
        check.assert_called_once_with(self.root, self.temp.name, prompt=False)

    def test_launcher_button_sits_beside_mod_manager(self):
        self.root.v_exe = tk.StringVar(master=self.root)
        tools, launch = tk.Frame(self.root), tk.Frame(self.root)
        tools.pack()
        launch.pack()
        self.root._mod_manager_btn = tk.Button(tools, text='📦 Mod Manager (2)')
        self.root._mod_manager_btn.pack(side='left')
        settings = tk.Button(tools, text='🎮 Game Settings')
        settings.pack(side='left')
        self.root._action_btn = tk.Button(launch, text='⚔  Join Server')
        self.root._action_btn.pack(side='left')
        with patch.object(client, '_startup'):
            client._ensure_button(self.root)
            self.root.update_idletasks()
        self.assertEqual(tools.pack_slaves(), [self.root._mod_manager_btn, self.root._sheikah_button, settings])

    def test_finished_window_attaches_when_the_addon_loaded_first(self):
        class Launcher(tk.Toplevel):
            def _reconcile_mods(self, host, exe, then=None, **options):
                pass

            def _set_sync_busy(self, busy):
                pass

        register = Mock()
        with patch.dict(sys.modules), patch.object(client, 'register_app_ready', register), \
                patch.object(client, '_app', return_value=None), patch.object(client, '_startup'):
            sys.modules.pop('client.core.launcher_window', None)
            client._install_ui()
            launcher = Launcher(self.root)
            self.addCleanup(launcher.destroy)
            launcher.v_exe = tk.StringVar(master=launcher)
            launcher._mod_manager_btn = tk.Button(launcher, text='📦 Mod Manager')
            launcher._mod_manager_btn.pack(side='left')
            register.call_args.args[0](launcher)
            launcher.update_idletasks()
        self.assertTrue(Launcher._reconcile_mods._sheikah_pack_hook)
        self.assertTrue(launcher._sheikah_button.winfo_exists())

    def test_launcher_button_falls_back_to_action_row(self):
        self.root.v_exe = tk.StringVar(master=self.root)
        row = tk.Frame(self.root)
        row.pack()
        self.root._action_btn = tk.Button(row, text='Join Server')
        self.root._action_btn.pack(side='left')
        with patch.object(client, '_startup'):
            client._ensure_button(self.root)
            self.root.update_idletasks()
        self.assertEqual(self.root._sheikah_button.master, row)

    def test_launcher_build_hook_works_without_theme_button_factory(self):
        class Launcher(tk.Toplevel):
            def _build_ui(self):
                self.v_exe = tk.StringVar(master=self)
                row = tk.Frame(self)
                row.pack()
                tk.Button(row, text='Mods').pack(side='left')

        module = SimpleNamespace(ClientLauncher=Launcher)
        with patch.dict(sys.modules, {'client.core.launcher_window': module}), \
                patch.object(client, '_app', return_value=None), \
                patch.object(client, '_startup'):
            client._install_ui()
            client._install_ui()
            launcher = Launcher(self.root)
            self.addCleanup(launcher.destroy)
            launcher._build_ui()
            launcher.update_idletasks()
            button = launcher._sheikah_button
            client._ensure_button(launcher)
            self.assertIs(launcher._sheikah_button, button)
            self.assertEqual(button.cget('text'), 'Sheikah Mods')


if __name__ == '__main__':
    unittest.main()
