"""Publication ordering must not leave new parts behind an old manifest on log failure."""
import unittest
from pathlib import Path
import yaml


class PublicationLogTransaction(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.path=Path(__file__).resolve().parents[1]/'.github/workflows/update_market_data.yml'
        cls.workflow=yaml.safe_load(cls.path.read_text())
        cls.steps={step['name']:step for step in cls.workflow['jobs']['update']['steps'] if 'name' in step}
        cls.names=list(cls.steps)

    def test_stochastic_appends_only_to_existing_operational_log(self):
        self.assertIn('tee -a logs/update.log',self.steps['Backfill only additive stochastic columns']['run'])
        self.assertIn('--pattern "logs/update.log"',self.steps['Upload operational log']['run'])
        self.assertNotIn('stochastic_backfill.log',self.path.read_text())

    def test_auxiliary_failures_happen_before_first_market_part_write(self):
        index=self.names.index
        for step in ('Require target session before any publication','Preserve validated candidate manifest','Upload operational log'):
            self.assertLess(index(step),index('Upload compressed master parts'))
        self.assertLess(index('Require target session before any publication'),index('Upload operational log'))

    def test_manifest_commit_precedes_optional_revision_cleanup(self):
        index=self.names.index
        self.assertLess(index('Upload compressed master parts'),index('Publish master manifest last'))
        for step in ('Prune superseded Drive revisions','Prune superseded manifest revisions'):
            self.assertLess(index('Publish master manifest last'),index(step))
            self.assertTrue(self.steps[step]['continue-on-error'])

    def test_original_rollback_still_precedes_etl_mutation(self):
        index=self.names.index
        self.assertLess(index('Verify and stage original publication rollback'),index('Update database'))
        self.assertLess(index('Preserve original publication rollback'),index('Update database'))

    def test_candidate_manifest_artifact_is_small_pinned_private_evidence(self):
        step=self.steps['Preserve validated candidate manifest']
        self.assertEqual(step['uses'],'actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9')
        self.assertEqual(step['with']['path'],'reports/master_manifest.json')
        self.assertEqual(step['with']['retention-days'],2)
        self.assertEqual(step['with']['if-no-files-found'],'error')


if __name__=='__main__':unittest.main()
