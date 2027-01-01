#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""tools/build --board-dir: a board outside this repository, without the tablet's touch controller, a keyboard cover, a pen,
a charge pump, a hall sensor or SDAM bytes of its own, configures and links only the drivers it lists."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest

REPO = Path(__file__).resolve().parents[2]
ERHAI = REPO / 'boards/erhai'
ABSENT = {'touch', 'touch.engine', 'keyboard', 'keyboard.layout', 'stylus.charger', 'power.pump', 'rtc', 'reset', 'sleep'}
# How the tablet's no-Android image gets its device tree: this board says nothing.
DEVICE_TREE = re.compile(r'(?m)^device_tree = .*\n')
SDAM = re.compile(r'(?m)^(?:trace_sdam_offset|sdam_(?:offset|stage_offset|header_offset|header_value)) *=.*\n')
MANIFEST = '''
drivers = "../drivers"
firmware = "../firmware"
pins = "../pins"
modules = ["NativeUfs", "ErhaiBootMailbox", "Sm8750Dpu", "ErhaiButtons", "Sm8750Thermal", "Sm8750Policy", "Lamp"]
[group.lamp]
modules = ["Lamp"]
'''
PROBE = '''
import json, runpy, sys
from pathlib import Path
build = runpy.run_path(sys.argv[1] + '/tools/build')
board = build['board_files']()
build['boot_arguments'].__globals__['wifi_country'] = lambda output: 'CN'
hook = runpy.run_path(sys.argv[1] + '/tools/boot-hook.py')
print(json.dumps({
    'groups': build['driver_groups'](), 'keys': build['driver_versions'](),
    'kernel': build['kernel_version'](), 'stage0': build['stage0_version'](),
    'stage0 to bootloader': build['stage0_version'](build['stage0_bootloader_flags']()),
    'firmware': build['firmware_version'](True),
    'arguments': build['boot_arguments'](Path('/none'), True).split(),
    'device tree': build['boot_device_tree'](Path('/none'), Path('/none')), 'stage0 flags': build['stage0_bootloader_flags'](),
    'modules': runpy.run_path(sys.argv[1] + '/tools/build-support/collection.py')['MODULES'],
    'programs': [p for p in ('Applications/ErhaiCamera.app/Contents/Info.plist', 'usr/local/bin/erhai-torch', 'usr/local/bin/erhai-bench')
                 if runpy.run_path(sys.argv[1] + '/tools/build-support/desktop.py')['has_hardware'](p, board['MODULES'])],
    'identity': runpy.run_path(sys.argv[1] + '/tools/project_identity.py')['firmware']()['system-firmware-version'],
    'lamp': str(board['container_path'](board['DRIVERS'] / 'lamp/compile.py')), 'docker': board['docker_args'](),
    'boot chain': {k: hook['load_board_config'](board['TOML'])[k] for k in ('sdam_offset', 'sdam_stage_offset')}}))
'''


class BoardDirectory(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.board = self.root / 'board'
        for name in ('board', 'drivers/lamp', 'firmware', 'pins'):
            (self.root / name).mkdir(parents=True)
        # The tablet's parameters without the sections of what this board lacks.
        sections = re.split(r'(?m)^(?=\[)', (ERHAI / 'board.toml').read_text())
        (self.board / 'board.toml').write_text(''.join(
            DEVICE_TREE.sub('', SDAM.sub('', text)) for text in sections if text.partition(']')[0].strip('[') not in ABSENT))
        shutil.copy(ERHAI / 'gop.toml', self.board)
        shutil.copy(ERHAI / 'erhai.dts', self.board / 'example.dts')
        (self.board / 'modules.toml').write_text(MANIFEST)
        (self.root / 'drivers/lamp/compile.py').write_text('')
        (self.root / 'VERSION').write_text('0.3.0\n')
        for command in (['init', '-q'], ['add', '-A'],
                        ['-c', 'user.name=T', '-c', 'user.email=t@example.invalid', 'commit', '-q', '-m', 'board: first']):
            subprocess.run(['git', '-C', self.root, *command], check=True)

    def probe(self, board=None):
        result = subprocess.run([sys.executable, '-c', PROBE, REPO], env=dict(os.environ, BOARD_DIR=str(board or self.board)),
                                stdout=subprocess.PIPE, text=True, check=True)
        return json.loads(result.stdout.splitlines()[-1])

    def test_only_what_the_board_has(self):
        found = self.probe()
        self.assertEqual(found['modules'], tomllib.loads(MANIFEST)['modules'])
        self.assertEqual(found['groups'], ['storage', 'display', 'input', 'thermal', 'policy', 'lamp'])
        self.assertEqual(set(found['keys']), set(found['groups']))
        self.assertEqual(found['lamp'], '/board/drivers/lamp/compile.py')
        self.assertIn('BOARD_DIR=/board/board', found['docker'])
        arguments = dict(a.partition('=')[::2] for a in found['arguments'])
        self.assertEqual((arguments['sm8750-sleep-wake'], arguments['sm8750-policy-lid']), ('0x5', '0'))
        self.assertEqual(found['boot chain'], {'sdam_offset': 0, 'sdam_stage_offset': 0})
        self.assertIsNone(found['device tree'])
        for name in ('sm8750-rtc', 'sm8750-rtc-sdam-offset', 'erhai-reset-cause-sdam', 'erhai-panic-record', 'sm8750-sleep-hall-gpio',
                     'sm8750-sleep-kbd-gpio'):
            self.assertNotIn(name, arguments)

    def test_a_key_wakes_only_a_board_that_can_tell_an_open_cover(self):
        toml = self.board / 'board.toml'
        bare = toml.read_text()
        hall = 'hall_gpio = 97\nlid_enabled = true\n'
        for keys, wake in ((hall, 0x7), ('kbd_gpio = 96\n', 0x5), (hall + 'kbd_gpio = 96\n', 0x17)):
            toml.write_text(f'{bare}\n[sleep]\n{keys}')
            self.assertIn(f'sm8750-sleep-wake={wake:#x}', self.probe()['arguments'])

    def test_a_stage_0_that_resets_to_the_bootloader_is_another_one(self):
        found = self.probe()
        self.assertEqual(found['stage0 flags'], '-DSTAGE0_REBOOT_PPID=0x71u -DSTAGE0_REBOOT_OFFSET=0x48u '
                         '-DSTAGE0_REBOOT_SHIFT=0x1u -DSTAGE0_REBOOT_MODE=0x2u')
        self.assertNotEqual(found['stage0'], found['stage0 to bootloader'])

    def test_the_board_s_boot_arguments_replace_the_desktop_s(self):
        toml = self.board / 'board.toml'
        toml.write_text(toml.read_text().replace('[boot]\n', '[boot]\narguments = ["sm8750-sleep=0", "sm8750-dpu-panel=1"]\n'))
        arguments = self.probe()['arguments']
        self.assertEqual([a for a in arguments if a.startswith('sm8750-sleep=')], ['sm8750-sleep=0'])
        self.assertIn('sm8750-dpu-panel=1', arguments)

    def test_a_change_to_the_board_changes_its_keys(self):
        before = self.probe()
        (self.root / 'drivers/lamp/compile.py').write_text('# changed\n')
        (self.board / 'uefi.patch').write_text('')
        after = self.probe()
        self.assertNotEqual(before['keys'].pop('lamp'), after['keys'].pop('lamp'))
        self.assertEqual(before['keys'], after['keys'])
        self.assertNotEqual(before['firmware'], after['firmware'])
        toml = self.board / 'board.toml'
        toml.write_text(re.sub(r'(?m)^(product-name = )"[^"]*"', r'\1"Example"', toml.read_text()))
        self.assertNotEqual(self.probe()['keys']['display'], after['keys']['display'])

    def test_generated_headers_leave_the_sdam_alone(self):
        out = self.root / 'header.h'
        subprocess.run([sys.executable, REPO / 'drivers/soc/usb/host/board-header.py', self.board / 'board.toml', out], check=True)
        text = out.read_text()
        self.assertIn('traceSdamOffset = 0x0;', text)
        self.assertIn('forceGen1 = true;', text)
        omitted = self.root / 'omitted-board.toml'
        omitted.write_text(re.sub(r'(?m)^force_gen1\s*=.*\n', '', self.board.joinpath('board.toml').read_text()))
        subprocess.run([sys.executable, REPO / 'drivers/soc/usb/host/board-header.py', omitted, out], check=True)
        self.assertIn('forceGen1 = false;', out.read_text())
        bad = self.root / 'bad-board.toml'
        bad.write_text(re.sub(r'(?m)^force_gen1\s*=.*$', 'force_gen1 = "false"', self.board.joinpath('board.toml').read_text()))
        r = subprocess.run([sys.executable, REPO / 'drivers/soc/usb/host/board-header.py', bad, out], capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)

    def test_the_desktop_is_the_board_s(self):
        toml = self.board / 'board.toml'
        toml.write_text(toml.read_text().replace('name = "onepluspad-2pro-macos"', 'name = "example-macos"'))
        found = self.probe()
        self.assertEqual(found['programs'], ['usr/local/bin/erhai-bench'])
        revision = subprocess.check_output(['git', '-C', self.root, 'rev-parse', '--short=12', 'HEAD'], text=True).strip()
        self.assertEqual(found['identity'], f'example-macos 0.3.0 ({revision})')

    def test_a_checkout_elsewhere_has_the_same_keys(self):
        with tempfile.TemporaryDirectory(prefix='another-place-') as other:
            shutil.copytree(self.root, Path(other).resolve() / 'deeper/repository')
            there = self.probe(Path(other).resolve() / 'deeper/repository/board')
        here = self.probe()
        for name in ('keys', 'kernel', 'stage0', 'firmware'):
            self.assertEqual(here[name], there[name], name)

    def test_a_source_archive_has_the_commit_and_the_keys_of_its_checkout(self):
        for name in ('.commit', '.gitattributes', '.gitignore'):
            shutil.copy(REPO / name, self.root)
        subprocess.run(['git', '-C', self.root, 'add', '-A'], check=True)
        subprocess.run(['git', '-C', self.root, '-c', 'user.name=T', '-c', 'user.email=t@example.invalid', 'commit', '-q',
                        '-m', 'board: name the commit in source archives'], check=True)
        with tempfile.TemporaryDirectory(prefix='archive-') as other:
            archive = subprocess.run(['git', '-C', self.root, 'archive', 'HEAD'], check=True, stdout=subprocess.PIPE).stdout
            subprocess.run(['tar', '-xC', other], input=archive, check=True)
            (Path(other) / 'drivers/lamp/__pycache__').mkdir()
            (Path(other) / 'drivers/lamp/__pycache__/compile.pyc').write_text('ignored')
            there = self.probe(Path(other).resolve() / 'board')
        here = self.probe()
        for name in ('identity', 'keys', 'kernel', 'stage0', 'firmware'):
            self.assertEqual(here[name], there[name], name)

    def test_what_is_released_for_the_board_is_its_repository_s(self):
        script = ("import runpy, sys; p = runpy.run_path(sys.argv[1] + '/tools/project_identity.py'); "
                  "print(p['RELEASES'], p['version'](), p['stage'](__import__('pathlib').Path(sys.argv[2])))")

        def stage(name):
            return subprocess.run([sys.executable, '-c', script, REPO, self.root / name], capture_output=True, text=True,
                                  env=dict(os.environ, BOARD_DIR=str(self.board)))
        self.assertIn('NOTICE', stage('without').stderr)
        (self.root / 'NOTICE').write_text('Of the board\n')
        (self.root / 'LICENSE').write_text('Of the board\n')
        done = stage('with')
        self.assertIn('/releases/download 0.3.0 ', done.stdout, done.stderr)
        installed = Path(done.stdout.partition(' 0.3.0 ')[2].strip())
        self.assertEqual((installed / 'NOTICE').read_text(), 'Of the board\n')
        self.assertEqual((installed / 'components/NOTICE').read_text(), (REPO / 'NOTICE').read_text())
        (self.root / 'VERSION').unlink()
        self.assertIn('the repository a board is in names the version', stage('unnamed').stderr)

    def test_the_board_brings_its_installation_environment(self):
        for target in (['bundle', '--layout', 'android-macos'], ['prebuilt', '--dist', str(self.root / 'dist')]):
            refused = subprocess.run([sys.executable, REPO / 'tools/build', '--board-dir', self.board, *target, '--inputs',
                                      self.root / 'in', '--output', self.root / 'out'], capture_output=True, text=True)
            self.assertEqual(refused.returncode, 2, refused.stderr)
            self.assertIn('needs its own installation environment: --installer-image', refused.stderr)
        refused = subprocess.run([sys.executable, REPO / 'tools/installer-build', '--inputs', self.root / 'in', '--output',
                                  self.root / 'out'], capture_output=True, text=True, env=dict(os.environ, BOARD_DIR=str(self.board)))
        self.assertEqual(refused.returncode, 2, refused.stderr)

    def test_the_option_wants_a_board_directory(self):
        command = [sys.executable, REPO / 'tools/build', '--board-dir']
        subprocess.run([*command, self.board, '--help'], check=True, stdout=subprocess.DEVNULL)
        refused = subprocess.run([*command, self.root / 'pins', '--help'], stderr=subprocess.PIPE, text=True)
        self.assertEqual(refused.returncode, 2)
        self.assertIn('no modules.toml', refused.stderr)

    def test_board_installer_layouts_filter_and_validate(self):
        board_toml = self.board / 'board.toml'
        base = board_toml.read_text()

        def load_layouts(snippet):
            board_toml.write_text(base.replace('[installer]\n', f'[installer]\n{snippet}\n', 1))
            return subprocess.run(
                [sys.executable, '-c', 'import json, runpy; print(json.dumps(runpy.run_path("tools/installer/layout.py")["LAYOUTS"]))'],
                cwd=REPO, env=dict(os.environ, BOARD_DIR=str(self.board)), capture_output=True, text=True)

        ok = load_layouts('layouts = ["android-macos", "macos"]')
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertEqual(json.loads(ok.stdout), ['android-macos', 'macos'])
        for bad in ('layouts = []', 'layouts = ["macos", "macos"]', 'layouts = ["bogus"]'):
            with self.subTest(bad=bad):
                res = load_layouts(bad)
                self.assertNotEqual(res.returncode, 0)
                self.assertIn('Invalid [installer] layouts', res.stderr)

    def test_installer_build_populate_rootfs_smoke_and_extra_modules(self):
        import gzip
        import runpy
        from unittest import mock
        ib = runpy.run_path(str(REPO / 'tools/installer-build'))
        work = self.root / 'ib-work'
        sysroot = work / 'sysroot'
        (sysroot / 'usr/bin').mkdir(parents=True)
        (sysroot / 'usr/bin/busybox').write_bytes(b'bb')
        for src in ib['PROGRAMS']:
            p = sysroot / src
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b'prog')
        (sysroot / 'usr/lib/aarch64-linux-gnu/ossl-modules').mkdir(parents=True)
        (sysroot / 'lib/aarch64-linux-gnu').mkdir(parents=True)
        (work / 'firmware').mkdir()
        (work / 'modules').mkdir()
        (work / 'modules/socinfo.ko').write_bytes(b'ko')
        (work / 'ui/licenses').mkdir(parents=True)
        (work / 'ui/erhai-installer-ui').write_bytes(b'ui')
        (work / 'ui/NotoSansCJKsc-Regular.otf').write_bytes(b'font')
        custom_init = work / 'custom-init'
        custom_init.write_text('#!/bin/sh\necho custom\n')
        root = work / 'root'
        with mock.patch.dict(ib['populate_rootfs'].__globals__, python=lambda _s, _r: None, apfs_tools=lambda _w, _r: None), \
                mock.patch.object(ib['subprocess'], 'run'):
            ib['populate_rootfs'](work, root, dict(sources=[], revision='deadbeef'),
                                  extra_applets=('od',), skip_applets=('reboot', 'poweroff'), init_source=custom_init)
        self.assertEqual((root / 'init').read_text(), custom_init.read_text())
        self.assertTrue((root / 'bin/od').is_symlink())
        self.assertFalse((root / 'bin/reboot').exists())
        self.assertFalse((root / 'bin/poweroff').exists())

        # smoke() forwards explicit board_dir as BOARD_DIR in the QEMU environment.
        (root / 'opt/erhai/bin').mkdir(parents=True, exist_ok=True)
        (root / 'usr/bin/python3').write_bytes(b'py')
        (root / 'usr/bin/python3').chmod(0o755)
        seen_envs = []

        def fake_smoke_run(cmd, env=None, **kw):
            seen_envs.append(dict(env or {}))
            if 'mkfs.fat' in str(cmd):
                return subprocess.CompletedProcess(cmd, 0, 'Usage: mkfs.fat\n', '')
            for name, spec in ib['PROBES'].items():
                if spec and str(cmd[3]).endswith('/' + name):
                    return subprocess.CompletedProcess(cmd, 0, spec[1] + '\n', '')
            return subprocess.CompletedProcess(cmd, 0, 'ok\n', '')

        with mock.patch.object(ib['subprocess'], 'run', side_effect=fake_smoke_run):
            ib['smoke'](root, Path('/bin/true'), work / 'cache', 1, board_dir='/opt/erhai/board-repo/board')
        self.assertTrue(seen_envs and all(e.get('BOARD_DIR') == '/opt/erhai/board-repo/board' for e in seen_envs))

        # modules() rejects extra-modules producing zero .ko files or colliding with existing .ko names.
        for case, create_ko, msg in (('empty', None, 'produced no .ko files'), ('collide', 'socinfo.ko', 'collides with existing')):
            with self.subTest(extra_modules=case):
                mwork = self.root / f'mod-{case}'
                (mwork / 'options.json').parent.mkdir(parents=True)
                (mwork / 'options.json').write_text(json.dumps(dict(jobs=1)))
                cfg = b'CONFIG_LOCALVERSION="-erhai"\n'
                (mwork / 'Image').write_bytes(b'Linux version 6.18.0-erhai ' + b'IKCFG_ST' + gzip.compress(cfg) + b'IKCFG_ED')
                (mwork / 'kobj/include/config').mkdir(parents=True)
                (mwork / 'kobj/include/config/kernel.release').write_text('6.18.0-erhai\n')
                (mwork / 'kobj/drivers/soc/qcom').mkdir(parents=True)
                (mwork / 'kobj/drivers/soc/qcom/socinfo.ko').write_bytes(b'ko')
                mod_dir = mwork / 'extra-modules/touch'
                mod_dir.mkdir(parents=True)
                if create_ko:
                    (mod_dir / create_ko).write_bytes(b'ko')
                with mock.patch.object(ib['subprocess'], 'run'), self.assertRaisesRegex(RuntimeError, msg):
                    ib['modules'](mwork)


if __name__ == '__main__':
    unittest.main()
