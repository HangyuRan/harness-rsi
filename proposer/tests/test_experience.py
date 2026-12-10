import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from proposer.stage_evolution import prepare
from proposer.stage_inputs import archive_tree, stage
from proposer.runner import verify_experience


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
            write(r/'evaluation-official/scores.csv', 'private judge scores')
            if n>=2:
                work = (self.root / ('bootstrap' if n == 2 else 'evolution/round-02'))/'run'
                tag = 'H0' if n==2 else 'H'
                for h in (work/'workspace'/tag, r/'h-used'):
                    write(h/'orchestrator.md', f'H{n-2}')
                    write(h/'capabilities/inspect/contract.json',{})
                write(work/'run-result.json',{'status':'completed'})
                write(work/'workspace'/('bootstrap_report.md' if n==2 else 'evolution_report.md'),f'R{n-1} report')
        r1=self.root/'round-01'
        stage(r1/'results/report.json',self.root/'bootstrap/inputs',r1/'datasets')

    def test_evolution_reuses_archives_and_accumulates_only_past_rounds(self):
        bootstrap = self.root/'bootstrap/inputs'
        index = json.loads((bootstrap/'index.json').read_text())
        row = index[0]
        attempt = row['attempts'][0]
        original = row['task']+'/original-instruction.md'
        history = attempt['directory']+'/file-history'
        self.assertFalse((bootstrap/original).exists())
        self.assertFalse((bootstrap/history).exists())
        self.assertNotIn('file_history', attempt)
        # Exercise reuse of an archive created before the two removals.
        write(bootstrap/original, 'original a')
        write(bootstrap/history/'edit', 'previous version')
        row['original_instruction'] = original
        attempt['file_history'] = history
        write(bootstrap/'index.json', index)
        inputs2=self.root/'evolution/round-02/inputs'
        src=prepare(self.root,2,inputs2,self.ids)
        self.assertEqual(src['current_h'],str(self.root/'round-02/h-used'))
        self.assertEqual(sorted(x.name for x in inputs2.iterdir()),
                         ['contract.schema.json','current_h','hooks.schema.json','memory','new_experience'])
        self.assertEqual(sorted(x.name for x in (inputs2/'memory/round-01').iterdir()),
                         ['experience','index.json','run-record.json'])
        self.assertEqual(sorted(p.name for p in (self.root/'bootstrap/inputs').iterdir()),
                         ['contract.schema.json', 'experience', 'hooks.schema.json', 'index.json', 'round1-run-record.json'])
        for inputs in (self.root/'bootstrap/inputs', inputs2):
            self.assertFalse(list(inputs.rglob('scores.csv')))
        for d in (inputs2/'new_experience',inputs2/'memory/round-01'):
            for t in json.loads((d/'index.json').read_text()):
                self.assertNotIn('original_instruction', t)
                self.assertFalse((d/t['task']/'original-instruction.md').exists())
                self.assertEqual((d/t['task']/'actor-prompt.txt').read_text(),'prompt '+t['id'])
                self.assertTrue((d/t['reference_images']/'desktop.jpg').is_file())
                self.assertTrue((d/t['provided_resources']/'logo.svg').is_file())
                self.assertTrue((d/t['generated_workspace']/'index.html').is_file())
                a=t['attempts'][0]
                self.assertNotIn('file_history', a)
                self.assertFalse((d/a['directory']/'file-history').exists())
                self.assertTrue((d/a['temporary_artifacts']/'v2w_prompt_1.txt').is_file())
                for f in [a['actor_stream'],a['receipt'],*a['native_trajectory']]:
                    self.assertTrue((d/f).is_file())
        self.assertTrue((self.root/'bootstrap/inputs/experience/a/attempts/1/actor-stream.jsonl').samefile(
            inputs2/'memory/round-01/experience/a/attempts/1/actor-stream.jsonl'))
        with patch('proposer.stage_evolution.stage_round',side_effect=AssertionError('repeat staging')):
            self.assertEqual(prepare(self.root,2,inputs2,self.ids), src)
        # Both historical archives were frozen before the review exports existed.
        legacy = [self.root/'bootstrap/inputs/index.json', inputs2/'new_experience/index.json']
        originals = {path: path.read_bytes() for path in legacy}
        for raw in originals.values():
            for row in json.loads(raw):
                self.assertNotIn('verification', row)
                self.assertNotIn('activity', row)
        for n, tasks in self.ids.items():
            review = self.root/f'round-{n:02}'/'review'
            for key in tasks:
                capture = review/'review-captures'/key
                write(capture/'review-summary.json', {'result':'partial'})
                write(capture/'desktop.png', 'desktop '+key)
                write(review/'review-evidence'/key/'activity.json', {'id':key})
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
        for n, tasks in self.ids.items():
            experience = inputs3/'new_experience' if n == 3 else memory/f'round-{n:02}'
            rows = json.loads((experience/'index.json').read_text())
            self.assertEqual([row['id'] for row in rows], tasks)
            for row in rows:
                evidence = experience/row['verification']
                self.assertEqual(json.loads((evidence/'review-summary.json').read_text())['result'], 'partial')
                self.assertEqual((evidence/'desktop.png').read_text(), 'desktop '+row['id'])
                self.assertEqual(json.loads((experience/row['activity']).read_text())['id'], row['id'])
        for path, raw in originals.items():
            self.assertEqual(path.read_bytes(), raw)
        self.assertTrue((memory/'round-02/experience/c/attempts/1/actor-stream.jsonl').samefile(
            inputs2/'new_experience/experience/c/attempts/1/actor-stream.jsonl'))

    def test_stage_reviews_for_new_and_historical_experience(self):
        first = self.root/'round-01'
        second = self.root/'round-02'
        legacy = self.root/'bootstrap/inputs'
        index_before = (legacy/'index.json').read_bytes()
        for directory, key, result in ((first, 'a', 'unavailable'), (second, 'c', 'partial')):
            review = directory/'review'
            capture = review/'review-captures'/key
            write(capture/'review-summary.json', {'mode': 'none', 'result': result})
            write(capture/'server.log', key+' server')
            write(capture/'viewports.json', 'unused')
            write(review/'review-evidence'/key/'activity.json', {'id': key})
        capture = second/'review/review-captures/c'
        for name in ('capture.json', 'browser.log', 'desktop.png', 'mobile.png'):
            write(capture/name, name)
        write(second/'results/webpage/c/.claude/hooks/prepare.sh', 'mounted H')
        inputs = self.root/'evolution/round-02/inputs'
        prepare(self.root, 2, inputs, self.ids)
        for directory, key, experience in ((first, 'a', inputs/'memory/round-01'),
                                          (second, 'c', inputs/'new_experience')):
            verify_experience(experience, round_record=True)
            row = json.loads((experience/'index.json').read_text())[0]
            verify = experience/row['verification']
            self.assertEqual(verify, experience/f'experience/{key}/verification')
            self.assertEqual(experience/row['activity'], experience/f'experience/{key}/activity.json')
            self.assertTrue((experience/row['activity']).samefile(
                directory/f'review/review-evidence/{key}/activity.json'))
            self.assertFalse((verify/'tablet.png').exists())
            self.assertFalse((verify/'viewports.json').exists())
            self.assertTrue((verify/'server.log').samefile(directory/f'review/review-captures/{key}/server.log'))
        self.assertFalse((inputs/'new_experience/experience/c/workspace/.claude/hooks').exists())
        self.assertTrue((inputs/'new_experience/experience/c/verification/mobile.png').is_file())
        self.assertFalse((legacy/'experience/a/verification').exists())
        self.assertEqual((legacy/'index.json').read_bytes(), index_before)

        # A later export failed before taking screenshots. Keep its diagnostics
        # together and preserve the earlier screenshots in the E2 archive.
        capture.rename(capture.with_name('old-c'))
        write(capture/'review-summary.json', {'result': 'unavailable'})
        write(capture/'server.log', 'new failure')
        (second/'review/review-evidence/c/activity.json').unlink()
        third = self.root/'evolution/round-03/inputs'
        prepare(self.root, 3, third, self.ids)
        copied = third/'memory/round-02/experience/c'
        previous = inputs/'new_experience/experience/c'
        self.assertEqual((copied/'verification/server.log').read_text(), 'new failure')
        self.assertFalse((copied/'verification/desktop.png').exists())
        self.assertEqual((previous/'verification/server.log').read_text(), 'c server')
        self.assertTrue((previous/'verification/desktop.png').is_file())
        self.assertTrue((copied/'activity.json').samefile(previous/'activity.json'))

    def test_stage_accepts_explicit_review_and_checks_indexed_paths(self):
        r = self.root/'round-01'
        review = self.root/'offline-review'
        write(review/'review-captures/a/review-summary.json', {'result': 'unavailable'})
        write(review/'review-evidence/a/activity.json', {})
        staged = self.root/'bootstrap/explicit'
        stage(r/'results/report.json', staged, r/'datasets', review=review)
        self.assertTrue((staged/'hooks.schema.json').is_file())
        verify_experience(staged)
        rows = json.loads((staged/'index.json').read_text())
        for field in ('verification', 'activity'):
            broken = [dict(rows[0], **{field:'missing'}), *rows[1:]]
            write(staged/'index.json', broken)
            with self.assertRaises(FileNotFoundError):
                verify_experience(staged)

    def test_review_symlink_cannot_read_outside_review(self):
        r = self.root/'round-01'
        review = r/'review/review-captures/a'
        review.mkdir(parents=True)
        (review/'server.log').symlink_to(r/'h-source.json')
        with self.assertRaisesRegex(ValueError, 'review'):
            stage(r/'results/report.json', self.root/'unsafe', r/'datasets')

    def test_optional_h_mounts_must_have_the_right_type_and_resolve_inside_h(self):
        used = self.root/'round-02/h-used'
        produced = self.root/'bootstrap/run/workspace/H0'
        inputs = self.root/'evolution/round-02/inputs'
        for name, kind in (('settings.json','directory'), ('hooks','file'),
                           ('settings.json','dangling'), ('hooks','outside')):
            with self.subTest(name=name, kind=kind):
                for h in (used, produced):
                    path = h/name
                    if kind == 'directory':
                        path.mkdir()
                    elif kind == 'file':
                        path.touch()
                    else:
                        path.symlink_to('missing' if kind == 'dangling' else self.root)
                with self.assertRaisesRegex(ValueError, name):
                    prepare(self.root, 2, inputs, self.ids)
                self.assertFalse(inputs.exists())
                for h in (used, produced):
                    if kind == 'directory':
                        (h/name).rmdir()
                    else:
                        (h/name).unlink()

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
