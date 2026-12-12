"""Offline validation for the bounded JSON ladder FB generator."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / '.deps')]
from cxp_project_codec import pack, unpack
from fb_ladder import inspect_ladder_definition, validate_ladder
from fb_models import adapt_fb_source
from fb_projects import build_project, inspect_project, load_project

CASES = ['fb_ladder_bool_project.json', 'fb_ladder_series_project.json',
         'fb_ladder_parallel_project.json', 'fb_ladder_move_project.json']
MODELS = ['CP1H-X', 'CP1H-XA', 'CP1H-Y', 'CP2E-E', 'CP2E-S',
          'CP2E-N_(Ethernet-Fins_Tcp)', 'CP2E-N_Ethernet']


class LadderFBTests(unittest.TestCase):
    def test_supported_forms_and_model_configs(self):
        for filename in CASES:
            spec, groups, kind, st_source, _, definition, instances = load_project(ROOT / 'examples' / filename)
            self.assertEqual(spec['language'], 'ladder')
            prototype = build_project((ROOT / 'generated/FB_DEMO.cxp').read_bytes(), spec, groups,
                                      kind, st_source, definition, instances)
            self.assertNotIn(b'boolpass', prototype)
            self.assertNotIn(b'FBType:="FBST";', prototype)
            for model in MODELS:
                with self.subTest(case=filename, model=model):
                    template = ROOT / 'generated/Template' / f'Template_{model}.cxp'
                    source, metadata = adapt_fb_source(prototype, template.read_bytes())
                    self.assertTrue(metadata['capability_preflight']['can_proceed'])
                    self.assertEqual(unpack(pack(source)), source)
                    report = inspect_project(source, groups, '', definition, instances,
                                             ladder=spec['ladder'])
                    self.assertEqual(report['language'], 'ladder')
                    self.assertEqual(len(report['instances']), 2)
                    inspect_ladder_definition(source, groups, spec['ladder'])

    def test_type_and_body_validation(self):
        _, groups, _, _, _, _, _ = load_project(ROOT / 'examples/fb_ladder_move_project.json')
        with self.assertRaisesRegex(ValueError, 'source must be UINT'):
            validate_ladder(groups, {'move': {'enable': 'Enable', 'source': 'Enable',
                                              'destination': 'Destination', 'comment': 'wrong type'}})
        with self.assertRaisesRegex(ValueError, 'exactly one'):
            validate_ladder(groups, {})
        with self.assertRaisesRegex(ValueError, 'declared BOOL'):
            validate_ladder(groups, {'logic': {'output': 'Destination', 'comment': 'wrong output',
                                               'contacts': [{'name': 'Enable', 'not': False, 'and': False}]}})


if __name__ == '__main__':
    unittest.main()
