"""A remote revision must be a positive integer even when its value compares equal."""
import unittest

from regression import authorize, h, request


class ObservedRevision(unittest.TestCase):
    def setUp(self):
        self.db = h.open_journal(':memory:')
        self.addCleanup(self.db.close)
        self.first = request()
        self.base = dict(rev=1, hash=h.digest(self.first['items']))

    def receipt(self, rev):
        return dict(self.first, intent='import', confirmed=True, evidence='fixture',
                    turn='first', observed=dict(self.base, rev=rev))

    def next_request(self):
        self.assertEqual(h.run(self.db, 'import-ack', self.receipt(1))['code'], 'ACK')
        change = request(rev=2, observed=self.base)
        change['items']['scene']['text'] = '日景'
        return change

    def test_import_boolean(self):
        result = h.run(self.db, 'import-ack', self.receipt(True))
        self.assertEqual(result['code'], 'NEED_PROOF')
        self.assertEqual(h.events(self.db), [])

    def test_import_float(self):
        result = h.run(self.db, 'import-ack', self.receipt(1.0))
        self.assertEqual(result['code'], 'NEED_PROOF')
        self.assertEqual(h.events(self.db), [])

    def test_preview_rejects_non_integers(self):
        change = self.next_request()
        for rev in (True, 1.0, '1', None):
            invalid = dict(change, observed=dict(self.base, rev=rev))
            self.assertEqual(h.run(self.db, 'plan', invalid)['code'], 'BASE_MISMATCH')

    def test_bad_base_preserves_permission(self):
        approved = authorize(self.db, self.next_request())
        before = h.events(self.db)
        for rev in (1.0, True):
            invalid = dict(approved, observed=dict(self.base, rev=rev))
            self.assertEqual(h.run(self.db, 'reserve', invalid)['code'], 'BASE_MISMATCH')
            self.assertEqual(h.events(self.db), before)
        self.assertEqual(h.run(self.db, 'reserve', approved)['code'], 'RESERVED')

    def test_integer_still_builds_a_verifiable_delta(self):
        change = self.next_request()
        approved = authorize(self.db, change)
        packet = h.run(self.db, 'reserve', approved)['packet']
        self.assertEqual(packet['mode'], 'DELTA')
        prior = dict(self.base, items=self.first['items'])
        prior.update({k: packet[k] for k in h.ROUTE})
        out = h.verify(dict(prior=prior, packets=[packet]))
        self.assertEqual(out['code'], 'VERIFIED')
        self.assertEqual(out['snapshot']['items'], change['items'])
