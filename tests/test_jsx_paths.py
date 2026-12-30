"""Opt-in syntax paths from local JSX callers. Project code must never execute."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from deploom_mcp.workspace_edits import _replacement_impact


@unittest.skipUnless(os.environ.get("DEPLOOM_MCP_TYPESCRIPT_PATH"), "requires the pinned parser")
class LocalJsxTests(unittest.TestCase):
    def impact(self, files):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work).resolve()
            project = root / 'project'
            for path, source in files.items():
                target = project / path
                target.parent.mkdir(exist_ok=True, parents=True)
                target.write_text(source, encoding='utf-8')
            with patch.dict(os.environ, DEPLOOM_MCP_STATE_DIR=str(root / 'state')):
                report = _replacement_impact(project, ['kit'])
        self.assertIn('scanned', report['coverage'], report)
        self.assertNotIn('private-value', json.dumps(report))
        return report, report['packages'][0]['sites']

    def test_scoped_reexports_follow_symbols_in_both_source_orders(self):
        report, sites = self.impact({
            'view/Checkout.tsx': """
                import { Save as Click } from '../ui';
                const page = <Click tone="private-value" />;
                const unrelated = Click => <Click hidden />;
                throw new Error('never execute');
            """,
            'ui/index.ts': "export { Primary as Save } from './parts';",
            'ui/parts.ts': "import { Button as B } from 'kit'; export { B as Primary };",
            'unrelated.tsx': "const Click = () => null; const x = <Click />;",
            'Direct.tsx': "import { Button } from 'kit'; const x = <Button onClick={f}/>;",
        })
        uses = [row for row in sites if row['form'] == 'JSX_COMPONENT']
        self.assertEqual([(r['path'], r['component'], r['props']) for r in uses],
                         [('Direct.tsx', 'Button', ['onClick']), ('view/Checkout.tsx', 'Button', ['tone'])])
        self.assertNotIn('via', uses[0])
        self.assertEqual([step['path'] for step in uses[1]['via']], ['ui/parts.ts', 'ui/index.ts'])
        self.assertEqual(report['authority'], 'SYNTAX_ONLY')

    def test_no_guessing_from_stars_cycles_collisions_or_nonruntime_exports(self):
        files = {
            'base.ts': "export { Button } from 'kit';",
            'type.ts': "export type { Button } from 'kit';",
            'star.ts': "export * from 'kit';",
            'loop.ts': "export { Button } from './loop';",
            'dupe.js': "export { Button } from 'kit';",
            'dupe.ts': "export const Button = null;",
            'clash.ts': "export { Button } from 'kit'; export { Button } from './base';",
            'shadow.tsx': "import { Button } from './base'; const page = Button => <Button />;",
            'only.tsx': "import type { Button } from './base'; const x = <Button/>;",
        }
        for i, name in enumerate(('type', 'star', 'loop', 'dupe', 'clash', '../base', 'base?private-value')):
            files[f'view{i}.tsx'] = f"import {{ Button }} from './{name}'; const x = <Button/>;"
        report, sites = self.impact(files)
        self.assertFalse(any('via' in row for row in sites))
        self.assertEqual(report['status'], 'UNKNOWN')

    def test_depth_and_spreads_are_bounded(self):
        files = {'0.ts': "export { Button } from 'kit';",
                 'Near.tsx': "import { Button } from './0'; const x = <Button {...p} />;",
                 'Far.tsx': "import { Button } from './7'; const y = <Button />;"}
        for i in range(1, 8):
            files[f'{i}.ts'] = f"export {{ Button }} from './{i-1}';"
        report, sites = self.impact(files)
        self.assertEqual([(s['path'], s['spread']) for s in sites if 'via' in s], [('Near.tsx', True)])
        self.assertEqual(report['status'], 'UNKNOWN')

    def test_trace_cart_via_simple_wrapper_without_inventing_forwarded_props(self):
        report, sites = self.impact({
            'Wrapper.tsx': """
                import { Button as Inner } from 'kit';
                export const Wrapped = ({ tone }) => <Inner tone={tone} label="private-value"/>;
            """,
            'ui.ts': "export { Wrapped as Save } from './Wrapper';",
            'Cart.tsx': """
                import { Save } from './ui';
                const page = <Save tone="private-value" label="ignored" extra/>;
                const item = Save => <Save nested/>;
            """,
        })
        uses = [row for row in sites if row['form'] == 'JSX_COMPONENT']
        self.assertEqual([(r['path'], r['component'], r['props']) for r in uses],
                         [('Wrapper.tsx', 'Button', ['tone', 'label']), ('Cart.tsx', 'Button', ['tone'])])
        self.assertEqual([x['kind'] for x in uses[1]['via']], ['WRAPPER', 'REEXPORT'])
        self.assertNotIn('ignored', json.dumps(report))

    def test_wrapper_rejects_spread_conditional_and_shadowed_target(self):
        report, sites = self.impact({
            'buttons.tsx': """
                import { Button } from 'kit';
                export function Good(p) { return <Button id={p.id} tone={p.value} />; }
                export const Shadow = Button => <Button />;
                export const Maybe = p => p && <Button/>;
                export const Wild = p => <Button {...p} />;
                export let Mutable = () => <Button />;
                export const Dynamic = p => <Button disabled={compute(p)}/>;
            """,
            'Page.tsx': """
                import { Good, Shadow, Maybe, Wild, Mutable, Dynamic } from './buttons';
                const page = <><Good id="private-value" tone="blue"/><Shadow/><Maybe/><Wild/><Mutable/><Dynamic/></>;
            """,
        })
        callers = [s for s in sites if s['path'] == 'Page.tsx']
        self.assertEqual(len(callers), 2)
        self.assertEqual([s['props'] for s in callers], [['id'], []])
        self.assertEqual(report['status'], 'UNKNOWN')

    def test_saturated_direct_sample_keeps_its_sites_and_shows_bounded_callers(self):
        files = {
            'Direct.tsx': "import { View } from 'kit'; const x = <>" + '<View/>' * 16 + "</>;",
            'Wrapper.tsx': "import { Icon } from 'kit'; export const Indicator = () => <Icon/>;",
        }
        _, before = self.impact(files)
        self.assertEqual(len(before), 16)
        files['Row.tsx'] = "import { Indicator } from './Wrapper'; const y = <>" + '<Indicator/>' * 6 + "</>;"
        report, after = self.impact(files)
        self.assertEqual([s for s in after if 'via' not in s], before)
        indirect = [s for s in after if 'via' in s]
        self.assertEqual([(s['path'], s['component']) for s in indirect], [('Row.tsx', 'Icon')] * 4)
        self.assertLessEqual(len(json.dumps(after)), 3000)
        self.assertGreater(report['coverage']['omittedObservations'], 0)
        self.assertEqual(report['status'], 'UNKNOWN')
