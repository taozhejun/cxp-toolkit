"""Comprehensive tests for all P0-P3 toolkit fixes and upgrades."""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / '.deps')]

from cxp_project_codec import pack, unpack
from cxp_serializer import extract_template_info
from env_tools import find_cxp_exe
from fb_ladder import assert_no_grid_collisions, ladder_body, ladder_rungs
from fb_projects import build_project, inspect_project, load_project
from generate_cxp import (
    build,
    build_unified,
    contact_instructions,
    rung_instructions,
    validate_spec,
    validate_spec_with_warnings,
)
from memory_map import (
    check_operand_for_model,
    format_mnemonic_operand,
    validate_bit_address,
    validate_contact_address,
    validate_word_address,
)
from model_capabilities import check_instructions, check_source
from plc_templates import build_from_template

TEMPLATES = ROOT / 'generated' / 'Template'


class UpgradeVerificationTests(unittest.TestCase):
    # --- P0-1: Real OR parallel FBLadder + zero grid collisions ---
    def test_fb_ladder_parallel_is_true_or_and_collision_free(self):
        spec_p, groups_p, *_ = load_project(ROOT / 'examples/fb_ladder_parallel_project.json')
        spec_s, groups_s, *_ = load_project(ROOT / 'examples/fb_ladder_series_project.json')
        _, _, elems_p = ladder_body(groups_p, spec_p['ladder'])
        _, _, elems_s = ladder_body(groups_s, spec_s['ladder'])
        assert_no_grid_collisions(elems_p)
        assert_no_grid_collisions(elems_s)
        joined_p = '\n'.join(elems_p)
        joined_s = '\n'.join(elems_s)
        # Parallel places PermitB on row y=1 and emits a vertical merge wire at (1,0)
        self.assertIn('0,0,1,1,1,1,PermitA, 0', joined_p)
        self.assertIn('0,1,1,1,1,1,PermitB, 0', joined_p)
        self.assertIn('1,0,1,1,0,4', joined_p)
        # Series places Stop on row y=0 col x=1 with no vertical wire and no coil overlap at (7,0)
        self.assertIn('1,0,1,1,1,1,Stop, 8', joined_s)
        self.assertNotIn(',0,4"', joined_s)
        self.assertNotIn('7,0,1,1,0,3', joined_s)

    def test_fb_ladder_wide_chain_and_multi_rung_nested_network(self):
        groups = {
            'inputs': [{'name': f'I{i}', 'type': 'BOOL', 'comment': ''} for i in range(9)] + [
                {'name': 'ValA', 'type': 'UINT', 'comment': ''},
                {'name': 'ValB', 'type': 'UINT', 'comment': ''},
            ],
            'outputs': [
                {'name': 'Out1', 'type': 'BOOL', 'comment': ''},
                {'name': 'Out2', 'type': 'BOOL', 'comment': ''},
                {'name': 'Res', 'type': 'UINT', 'comment': ''},
            ],
            'locals': [{'name': 'Latch', 'type': 'BOOL', 'comment': ''}],
        }
        body = {
            'rungs': [
                {
                    'comment': '9 contacts in series dynamically widens coil column past 7',
                    'contacts': [{'name': f'I{i}', 'not': False, 'and': i > 0} for i in range(9)],
                    'coil': 'Out1',
                },
                {
                    'comment': '(I0 OR I1) AND (I2 OR NOT I3) with inline compare and parallel outputs',
                    'network': {
                        'all': [
                            {'any': [{'name': 'I0'}, {'name': 'I1'}]},
                            {'any': [{'name': 'I2'}, {'name': 'I3', 'not': True}]},
                            {'compare': {'op': '>=', 'left': 'ValA', 'right': 'ValB'}},
                        ]
                    },
                    'outputs': [
                        {'set': 'Latch'},
                        {'move': {'source': 'ValA', 'destination': 'Res'}},
                        {'coil': 'Out2'},
                    ],
                },
            ]
        }
        rungs = ladder_rungs(groups, body)
        self.assertEqual(len(rungs), 2)
        for _, _, elems in rungs:
            assert_no_grid_collisions(elems)
        self.assertIn('9,0,1,1,1,2,Out1, 0', '\n'.join(rungs[0][2]))
        self.assertIn('>=(325), 0,ValA, 0,ValB, 0', '\n'.join(rungs[1][2]))

    # --- P0-2: Clean template-native FB serializer (zero CJ2M leakage & zero 15-addr hack) ---
    def test_clean_cp2e_fb_has_no_cj2m_leakage_or_address_collision_hack(self):
        tpl = (TEMPLATES / 'Template_CP2E-E.cxp').read_bytes()
        # Simultaneously uses 0.00 & 6.00 and D100 & D610 — previously crashed clean_template()!
        spec = {
            'definition': 'DualAddrTest',
            'comment': 'Verify no CJ2M leakage and no remapping crash',
            'language': 'st',
            'st_source': 'OutA := InA AND InB;\nOutW := InW1 + InW2;\n',
            'inputs': [
                {'name': 'InA', 'type': 'BOOL'},
                {'name': 'InB', 'type': 'BOOL'},
                {'name': 'InW1', 'type': 'INT'},
                {'name': 'InW2', 'type': 'INT'},
            ],
            'outputs': [
                {'name': 'OutA', 'type': 'BOOL'},
                {'name': 'OutW', 'type': 'INT'},
            ],
            'locals': [{'name': 'Acc', 'type': 'DINT', 'retain': True}],
            'instances': [{
                'name': 'Inst1',
                'enable_address': 'W0.00',
                'bindings': {
                    'InA': '0.00', 'InB': '6.00',
                    'InW1': 'D100', 'InW2': 'D610',
                    'OutA': 'H0.00', 'OutW': 'W10',
                },
            }],
        }
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / 'dual.json'
            p.write_text(json.dumps(spec), encoding='utf-8')
            loaded_spec, groups, kind, st, _, defn, instances = load_project(p, model='CP2E/E')
        source = build_project(tpl, loaded_spec, groups, kind, st, defn, instances)
        text = source.decode('gbk')
        self.assertNotIn('CJ2MSupportVersion', text)
        self.assertNotIn('43 4A 32 4D 20 43 50 55 33 35', text)
        self.assertNotIn('StartAddress:="E0_0"', text)
        self.assertIn('StartAddress:="D0"', text)
        self.assertIn('BR0:="T256,0"', text)
        self.assertIn('BR1:="C256,0"', text)
        self.assertIn('1,InW1,1,,0,0,0,', text)
        self.assertIn('0,Acc,3,,0,0,1,', text)
        self.assertEqual(unpack(pack(source)), source)
        inspect_project(source, groups, st, defn, instances)
        # P0-3: No false-positive task_unverified warning!
        cap = check_source(source)
        self.assertTrue(cap['can_proceed'])
        self.assertNotIn('task_unverified', [i['code'] for i in cap['issues']])

    # --- P1-1: Per-model memory map (CIO/W/H/A/D/E) ---
    def test_memory_map_areas_and_model_bounds(self):
        validate_bit_address('W127.15', 'CP2E/E', writable=True)
        validate_bit_address('H127.15', 'CP2E/E', writable=True)
        validate_contact_address('P_1s', 'CP2E/E')
        validate_contact_address('A400.00', 'CP2E/E')
        validate_word_address('CIO100', 'CP2E/E', writable=True)
        self.assertEqual(format_mnemonic_operand('CIO100'), '100')
        with self.assertRaises(ValueError):
            validate_bit_address('W100.00', 'CP1E/N40', writable=True)
        with self.assertRaises(ValueError):
            validate_bit_address('H50.00', 'CP1E/N40', writable=True)
        with self.assertRaises(ValueError):
            validate_word_address('D4096', 'CP2E/E')
        validate_word_address('D8191', 'CP2E/S')
        validate_word_address('D16383', 'CP2E-N/N')
        with self.assertRaises(ValueError):
            validate_bit_address('A400.00', 'CP2E/E', writable=True)  # read-only A0..A447
        ok, err = check_operand_for_model('D8192', 'CP2E/E')
        self.assertFalse(ok)
        self.assertIn('D4095', err)
        # Non-10ms MSKS 4 interval no longer emits spurious warning
        res = check_instructions('CP2E/E', [('r0', 'MSKS(690) 4 #0020')], tasks=[1])
        self.assertTrue(res['can_proceed'])
        self.assertNotIn('msks_interval_unverified', [i['code'] for i in res['issues']])

    # --- P1-2 & P1-3: Unlocked multi-model templates + unified ladder & multi-FB ---
    def test_unlocked_template_ladder_with_cp1h_tc_mode_and_subroutines(self):
        spec = {
            'name': 'CP1H_Full_Ladder',
            'symbols': [
                {'name': 'RunFlag', 'address': 'W0.00', 'type': 'BOOL', 'comment': ''},
                {'name': 'RetLatch', 'address': 'H0.00', 'type': 'BOOL', 'comment': '保持位'},
                {'name': 'Val', 'address': 'D100', 'type': 'INT', 'comment': '数值'},
            ],
            'rungs': [
                {
                    'comment': 'ANDLD/ORLD nested tree + multi-action rung',
                    'contacts': {
                        'all': [
                            {'any': [{'address': '0.00'}, {'address': 'W0.00'}]},
                            {'any': [{'address': '0.01', 'not': True}, {'op': '>=S', 'left': 'D100', 'right': '+10'}]},
                        ]
                    },
                    'actions': [
                        {'output': 'H0.00'},
                        {'move': {'source': '&100', 'destination': 'W10'}},
                    ],
                },
                {
                    'comment': 'Binary timer auto-sets TCSettingBinary:=1 on CP1H',
                    'timer': {'instruction': 'TIMX', 'number': 1, 'preset': '&50',
                              'enable': [{'op': 'LD', 'address': 'H0.00'}]},
                },
                {
                    'comment': 'Multiple writes to D100 allowed with warning',
                    'contacts': [{'op': 'LD', 'address': '0.02'}, {'op': 'OR<', 'left': 'D100', 'right': '&5'}],
                    'move': {'source': '&0', 'destination': 'D100'},
                },
                {
                    'comment': 'Second write to D100 on another condition',
                    'contacts': [{'op': 'LD', 'address': '0.03'}],
                    'move': {'source': '&20', 'destination': 'D100'},
                },
                {
                    'comment': 'Multiple IL closed by single ILC (OMRON native semantics) + subroutine call',
                    'contacts': [{'op': 'LD', 'address': 'P_On'}],
                    'interlock': True,
                },
                {'contacts': [{'op': 'LD', 'address': '0.04'}], 'interlock': True},
                {'contacts': [{'op': 'LD', 'address': '0.05'}], 'call': 0},
                {'interlock_end': True},
            ],
            'subroutines': [
                {'number': 0, 'rungs': [{'contacts': [{'op': 'LD', 'address': 'P_On'}], 'call': 1}]},
                {'number': 1, 'rungs': [{'contacts': [{'op': 'LD', 'address': 'P_On'}], 'increment': 'D100'}]},
            ],
        }
        project, meta = build_from_template(spec, TEMPLATES / 'Template_CP1H-X.cxp')
        text = project.decode('gbk')
        self.assertTrue(meta['tc_binary'])
        self.assertIn('TCSettingBinary:=1;', text)
        self.assertIn('ANDLD', text)
        self.assertIn('OR< D100 &5', text)
        self.assertIn('OR>=S D100 +10', text)
        self.assertTrue(any('Multiple writes to D100' in w for w in meta['warnings']))
        self.assertEqual(unpack(pack(project)), project)

    def test_subroutine_cycle_and_strict_mode_rejected(self):
        cyclic = {
            'name': 'CyclicSub',
            'rungs': [{'contacts': [{'op': 'LD', 'address': '0.00'}], 'call': 0}],
            'subroutines': [
                {'number': 0, 'rungs': [{'contacts': [{'op': 'LD', 'address': 'P_On'}], 'call': 1}]},
                {'number': 1, 'rungs': [{'contacts': [{'op': 'LD', 'address': 'P_On'}], 'call': 0}]},
            ],
        }
        with self.assertRaisesRegex(ValueError, 'Recursive subroutine call cycle'):
            validate_spec(cyclic)
        dup_strict = {
            'name': 'StrictDup',
            'strict_unique_writes': True,
            'rungs': [
                {'input': '0.00', 'output': 'W0.00'},
                {'input': '0.01', 'output': 'W0.00'},
            ],
        }
        with self.assertRaisesRegex(ValueError, 'Duplicate output'):
            validate_spec(dup_strict)

    def test_unified_mixed_ladder_and_multi_fb_st_plus_ladder_on_cp2e(self):
        spec = {
            'name': 'MixedPlantCP2E',
            'symbols': [
                {'name': 'AutoMode', 'address': 'W0.00', 'type': 'BOOL', 'comment': '自动模式'},
                {'name': 'FaultBit', 'address': 'H0.00', 'type': 'BOOL', 'comment': '故障锁存'},
            ],
            'function_blocks': [
                {
                    'definition': 'ScaleReal',
                    'language': 'st',
                    'comment': '整型转浮点缩放',
                    'inputs': [
                        {'name': 'RawIn', 'type': 'INT', 'comment': '原始值'},
                        {'name': 'Gain', 'type': 'REAL', 'comment': '增益'},
                    ],
                    'outputs': [{'name': 'ScaledOut', 'type': 'REAL', 'comment': '缩放值'}],
                    'locals': [{'name': 'Tmp', 'type': 'REAL', 'comment': ''}],
                    'st_source': 'Tmp := INT_TO_REAL(RawIn);\nScaledOut := Tmp * Gain;\n',
                    'instances': [{
                        'name': 'Scaler_1',
                        'enable_address': 'W0.00',
                        'bindings': {'RawIn': 'D100', 'Gain': 'D102', 'ScaledOut': 'D104'},
                    }],
                },
                {
                    'definition': 'PermitOr',
                    'language': 'ladder',
                    'comment': '两路并联许可',
                    'inputs': [
                        {'name': 'P1', 'type': 'BOOL', 'comment': '许可1'},
                        {'name': 'P2', 'type': 'BOOL', 'comment': '许可2'},
                    ],
                    'outputs': [{'name': 'Ok', 'type': 'BOOL', 'comment': '允许'}],
                    'locals': [],
                    'ladder': {
                        'rungs': [{
                            'comment': 'P1或P2接通输出Ok',
                            'contacts': [
                                {'name': 'P1', 'not': False, 'and': False},
                                {'name': 'P2', 'not': False, 'and': False},
                            ],
                            'coil': 'Ok',
                        }]
                    },
                    'instances': [{
                        'name': 'Permit_1',
                        'bindings': {'P1': '0.00', 'P2': '0.01', 'Ok': 'W0.01'},
                    }],
                },
            ],
            'rungs': [
                {'contacts': [{'op': 'LD', 'address': '0.02'}], 'output': 'W0.00', 'comment': '自动模式输入'},
                {'fb_call': 'Permit_1'},
                {'fb_call': 'Scaler_1'},
                {'contacts': [{'op': 'LD', 'address': 'W0.01'}, {'op': 'AND', 'address': 'W0.00'}],
                 'output': '100.00', 'comment': '许可且自动时输出'},
            ],
        }
        project, meta = build_from_template(spec, TEMPLATES / 'Template_CP2E-E.cxp')
        text = project.decode('gbk')
        self.assertEqual(meta['function_block_count'], 2)
        self.assertEqual(meta['fb_instance_count'], 2)
        self.assertIn('FBType:="FBST";', text)
        self.assertIn('FBType:="FBLadder";', text)
        self.assertIn('TaskID:=0;', text)
        self.assertIn('TaskID:=1;', text)
        self.assertIn('FBCALL\x11Permit_1\x11', text)
        self.assertIn('FBCALL\x11Scaler_1\x11', text)
        self.assertIn('OUT 100.00', text)
        self.assertNotIn('CJ2MSupportVersion', text)
        self.assertEqual(unpack(pack(project)), project)

    def test_cp2e_rejects_var_in_out_while_cj2m_allows_it(self):
        spec = {
            'name': 'InOutCheck',
            'function_blocks': [{
                'definition': 'BumpWord',
                'language': 'st',
                'inputs': [{'name': 'Trig', 'type': 'BOOL'}],
                'outputs': [{'name': 'Done', 'type': 'BOOL'}],
                'inouts': [{'name': 'Counter', 'type': 'UINT'}],
                'locals': [],
                'st_source': 'IF Trig THEN Counter := Counter + 1; END_IF;\nDone := Trig;\n',
                'instances': [{
                    'name': 'Bump1',
                    'bindings': {'Trig': 'W0.00', 'Counter': 'D100', 'Done': 'W0.01'},
                }],
            }],
        }
        # CJ2M allows VAR_IN_OUT cleanly
        cj2m_bytes, _ = build_unified(spec, template_bytes=None)
        self.assertTrue(check_source(cj2m_bytes)['can_proceed'])
        # CP2E rejects VAR_IN_OUT cleanly at preflight
        with self.assertRaisesRegex(ValueError, 'VAR_IN_OUT'):
            build_from_template(spec, TEMPLATES / 'Template_CP2E-E.cxp')

    def test_cp1e_rejects_fb_but_allows_full_ladder(self):
        ladder_spec = {
            'name': 'CP1E_Ladder',
            'rungs': [
                {'contacts': [{'op': 'LD', 'address': '0.00'}, {'op': 'AND', 'address': 'W10.00'}],
                 'move': {'source': '&123', 'destination': 'D100'}},
                {'contacts': [{'op': 'LD', 'address': 'P_1s'}], 'output': 'H0.00'},
            ],
        }
        proj, meta = build_from_template(ladder_spec, TEMPLATES / 'Template_CP1E-N40.cxp')
        self.assertEqual(meta['model'], 'CP1E/N40')
        self.assertEqual(unpack(pack(proj)), proj)
        # Out of range W100.00 rejected on CP1E/N40
        bad_spec = {'name': 'BadCP1E', 'rungs': [{'input': '0.00', 'output': 'W100.00'}]}
        with self.assertRaisesRegex(ValueError, 'W0..W99'):
            build_from_template(bad_spec, TEMPLATES / 'Template_CP1E-N40.cxp')

    def test_env_tools_cxp_discovery(self):
        exe = find_cxp_exe()
        self.assertTrue(exe.is_file())


if __name__ == '__main__':
    unittest.main()
