"""Clean named multi-instance CP FB project tests."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / '.deps')]
from cxp_project_codec import pack, unpack
from fb_models import adapt_fb_source
from fb_projects import build_project, inspect_project, load_project


class CleanFBProjectTests(unittest.TestCase):
    def load(self):
        return load_project(ROOT / 'examples/fb_multi_accumulator_project.json')

    def build(self, template='Template_CP2E-E.cxp'):
        spec, groups, kind, st_source, _, definition, instances = self.load()
        source = build_project((ROOT / 'generated/FB_DEMO.cxp').read_bytes(), spec, groups, kind,
                               st_source, definition, instances)
        result, metadata = adapt_fb_source(source, (ROOT / 'generated/Template' / template).read_bytes())
        self.assertEqual(unpack(pack(result)), result)
        report = inspect_project(result, groups, st_source, definition, instances)
        self.assertEqual([x['name'] for x in report['instances']], ['Accumulator_A', 'Accumulator_B'])
        self.assertEqual([x['storage_words'] for x in report['instances']], [9, 9])
        self.assertNotIn('boolpass', result.decode('gbk'))
        return report

    def test_cp2e_and_cp1h_clean_named_dual_instances(self):
        for template in ('Template_CP1H-X.cxp', 'Template_CP1H-XA.cxp', 'Template_CP1H-Y.cxp',
                         'Template_CP2E-E.cxp', 'Template_CP2E-S.cxp', 'Template_CP2E-N_Ethernet.cxp'):
            with self.subTest(template=template):
                self.build(template)

    def test_invalid_bindings_and_duplicate_names_rejected(self):
        spec, groups, kind, st_source, _, definition, instances = self.load()
        bad = deepcopy(instances)
        bad[1]['name'] = 'accumulator_a'
        with self.assertRaisesRegex(ValueError, 'unique'):
            build_project((ROOT / 'generated/FB_DEMO.cxp').read_bytes(), spec, groups, kind,
                          st_source, definition, bad)
        bad = deepcopy(instances)
        bad[1]['bindings']['Step'] = 'D360'
        bad[1]['bindings']['Trigger'] = 'D360'
        with self.assertRaisesRegex(ValueError, 'cannot bind multiple parameters'):
            build_project((ROOT / 'generated/FB_DEMO.cxp').read_bytes(), spec, groups, kind,
                          st_source, definition, bad)
        bad = deepcopy(instances)
        bad[1]['enable'] = '5.00'
        bad[1]['bindings']['Step'] = '5.00'
        with self.assertRaisesRegex(ValueError, 'cannot overlap'):
            build_project((ROOT / 'generated/FB_DEMO.cxp').read_bytes(), spec, groups, kind,
                          st_source, definition, bad)


if __name__ == '__main__':
    unittest.main()
