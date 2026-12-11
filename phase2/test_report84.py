"""No inference: schedule fidelity, failure accounting and write protection."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
import run_report84 as entry

class ScheduleTests(unittest.TestCase):
    def test_archived_selection_and_order(self):
        sys.path[:0] = [str(entry.SOURCE/'phase2'), str(entry.SOURCE/'phase2/deepseek_tools')]
        import run_minimal_316 as original
        schedule = entry.plan()
        self.assertEqual(schedule['a_specs'], [x for x in original.a_cases() if x['repetition']==1])
        self.assertEqual(schedule['b_specs'], [x for x in original.b_cases() if x['repetition']==1])
        seen=[]
        def b(spec,*args):
            seen.append(('B',spec['case_id'],spec['strategy']))
            return {'complete':False, 'method':spec['strategy']}
        def a(spec,*args):
            seen.append(('A',spec['task'],spec['method_order']))
            return {'prefix_failed':False}, [{'complete':False,'method':m} for m in spec['method_order']]
        fake=SimpleNamespace(rs=SimpleNamespace(run_b_case=b),run_v5=SimpleNamespace(run_case=a),atomic_write=original.atomic_write)
        with tempfile.TemporaryDirectory() as d:
            r=entry.execute_schedule(schedule,{},Path(d),SimpleNamespace(snapshot=lambda:{}),None,fake)
            self.assertEqual((len(r['a_outcomes']),len(r['b_outcomes'])),(48,36))
            self.assertEqual([x[0] for x in seen],['B']*36+['A']*12)
            self.assertTrue(all(not x['complete'] for x in r['a_outcomes']+r['b_outcomes']))
    def test_interruption_keeps_completed_results(self):
        calls=[]
        def b(spec,*args):
            calls.append(spec)
            if len(calls)==2: raise RuntimeError('synthetic interruption')
            return {'complete':False}
        def write(p,v):p.write_text(json.dumps(v))
        fake=SimpleNamespace(rs=SimpleNamespace(run_b_case=b),atomic_write=write)
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(RuntimeError):
                entry.execute_schedule(entry.plan(),{},Path(d),SimpleNamespace(snapshot=lambda:{}),None,fake)
            r=json.loads((Path(d)/'summary.json').read_text())
            self.assertEqual(r['status'],'interrupted')
            self.assertEqual(r['attempted_b'],2)
            self.assertEqual(len(r['b_outcomes']),1)
    def test_default_is_plan_only(self):
        p=subprocess.run([sys.executable,str(Path(entry.__file__))],capture_output=True,text=True,check=True)
        self.assertEqual(json.loads(p.stdout)['a_planned_branches'],48)

if __name__=='__main__':unittest.main()
