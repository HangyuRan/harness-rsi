import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from proposer.stage_evolution import prepare
from proposer.stage_inputs import archive_tree, stage


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value) if not isinstance(value, str) else value)


class EvolutionInputs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'formal'
        self.ids = {1: ['a', 'b'], 2: ['c'], 3: ['d', 'e', 'f']}
        for n, ids in self.ids.items():
            r = self.root / f'round-{n:02}'
            write(r/'h-source.json',json.dumps(None if n==1 else 'archived H'))
            write(r/'tasks.txt', '\n'.join(ids)+'\n')
            rows = []
            for task in ids:
                data = r/'datasets'
                raw = r/'results'
                attempt = raw/'_control/attempts'/task/'1'
                workspace = raw/'webpage'/task
                write(data/'task-inputs'/task/'original-instruction.md', 'original '+task)
                write(data/'webpage'/task/'prototypes/desktop.jpg', 'reference')
                write(data/'webpage'/task/'resources/logo.svg', '<svg/>')
                write(attempt/'tmp/v2w_prompt_1.txt','prompt '+task)
                write(attempt/'actor-stream.jsonl','stream')
                write(attempt/'trace/actor.jsonl','native')
                write(attempt/'receipt.json',{'status':'success'})
                write(attempt/'file-history/edit','previous version')
                write(workspace/'index.html','webpage')
                rows.append({'id':task, 'status':'success','workspace':str(workspace),
                             'attempts':[{'number':1,'directory':str(attempt)}]})
            write(r/'results/report.json',rows)
            if n>=2:
                work = (self.root / ('bootstrap' if n == 2 else 'evolution/round-02'))/'run'
                tag = 'H0' if n==2 else 'H'
                for h in (work/'workspace'/tag, r/'h-used'):
                    write(h/'orchestrator.md', f'H{n-2}')
                    write(h/'capabilities/inspect/contract.json',{})
                write(work/'run-result.json',{'status':'completed'})
                write(work/'workspace'/('bootstrap_report.md' if n==2 else 'evolution_report.md'),f'R{n-1} report')
        r1=self.root/'round-01'
        stage(r1/'results/report.json',r1/'datasets/task-inputs',self.root/'bootstrap/inputs')

    def test_evolution_reuses_archives_and_accumulates_only_past_rounds(self):
        inputs2=self.root/'evolution/round-02/inputs'
        src=prepare(self.root,2,inputs2,self.ids)
        self.assertEqual(src['current_h'],str(self.root/'round-02/h-used'))
        self.assertEqual(sorted(x.name for x in inputs2.iterdir()),
                         ['contract.schema.json','current_h','memory','new_experience'])
        self.assertEqual(sorted(x.name for x in (inputs2/'memory/round-01').iterdir()),
                         ['experience','index.json','run-record.json'])
        self.assertTrue((self.root/'bootstrap/inputs/README.md').is_file())
        for d in (inputs2/'new_experience',inputs2/'memory/round-01'):
            for t in json.loads((d/'index.json').read_text()):
                self.assertEqual((d/t['task']/'actor-prompt.txt').read_text(),'prompt '+t['id'])
                self.assertTrue((d/t['reference_images']/'desktop.jpg').is_file())
                self.assertTrue((d/t['provided_resources']/'logo.svg').is_file())
                self.assertTrue((d/t['generated_workspace']/'index.html').is_file())
                a=t['attempts'][0]
                for f in [a['actor_stream'],a['receipt'],*a['native_trajectory']]:
                    self.assertTrue((d/f).is_file())
        self.assertTrue((self.root/'bootstrap/inputs/experience/a/attempts/1/actor-stream.jsonl').samefile(
            inputs2/'memory/round-01/experience/a/attempts/1/actor-stream.jsonl'))
        with patch('proposer.stage_evolution.stage_round',side_effect=AssertionError('repeat staging')):
            self.assertEqual(prepare(self.root,2,inputs2,self.ids), src)
        inputs3=self.root/'evolution/round-03/inputs'
        prepare(self.root,3,inputs3,self.ids)
        memory=inputs3/'memory'
        index=json.loads((memory/'index.json').read_text())
        self.assertEqual([r['round'] for r in index['rounds']],[1,2])
        self.assertEqual([r['harness'] for r in index['rounds']],[None,'H0'])
        self.assertEqual([r['output_harness'] for r in index['reports']],['H0','H1'])
        for r in index['rounds']:
            for k in ('index','run_record','report'):
                self.assertTrue((memory/r[k]).is_file())
        self.assertEqual([t['id'] for t in json.loads((inputs3/'new_experience/index.json').read_text())],self.ids[3])
        self.assertTrue((memory/'round-02/experience/c/attempts/1/actor-stream.jsonl').samefile(
            inputs2/'new_experience/experience/c/attempts/1/actor-stream.jsonl'))

    def test_wrong_version_unfinished_output_and_reordered_round_are_rejected(self):
        inputs=self.root/'evolution/round-02/inputs'
        with self.assertRaisesRegex(ValueError,'task list'):
            prepare(self.root,2,inputs,dict(self.ids)|{1:['b','a']})
        work=self.root/'bootstrap/run'
        write(work/'run-result.json',{'status':'running'})
        with self.assertRaisesRegex(ValueError,'completed'):
            prepare(self.root,2,inputs,self.ids)
        write(work/'run-result.json',{'status':'completed'})
        write(self.root/'round-02/h-used/orchestrator.md','different version')
        with self.assertRaisesRegex(ValueError,'differs'):
            prepare(self.root,2,inputs,self.ids)
        self.assertFalse(inputs.exists())

    def test_archive_files_and_links_are_portable(self):
        src=self.root/'sample'
        write(src/'file','sample')
        (src/'alias').symlink_to('file')
        (src/'outside').symlink_to('/proc/self/environ')
        (src/'missing').symlink_to('missing-target')
        out=self.root/'export'
        missing=archive_tree(src,out)
        self.assertTrue((src/'file').samefile(out/'alias'))
        self.assertFalse((out/'outside').is_symlink())
        self.assertEqual({r['path'] for r in missing},{'outside','missing'})
        assets = self.root/'trusted/assets'
        write(assets/'logo.svg','picture')
        materials = self.root/'trusted/resources'
        materials.mkdir()
        (materials/'symbol.svg').symlink_to('../assets/logo.svg')
        archive_tree(materials, self.root/'safe', materials_root=assets.parent)
        self.assertTrue((assets/'logo.svg').samefile(self.root/'safe/symbol.svg'))
        (materials/'external').symlink_to(src/'file')
        with self.assertRaisesRegex(ValueError,'outside the prepared dataset'):
            archive_tree(materials, self.root/'unauthorized', materials_root=assets.parent)



if __name__ == '__main__':
    unittest.main()
