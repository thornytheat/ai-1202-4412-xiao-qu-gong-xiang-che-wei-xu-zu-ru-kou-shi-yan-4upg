from dataclasses import asdict

from ..storage import Edition, Problem, encoded, fingerprint, key, many, whole
from ..lease_intent.contracts import LeaseIntentAlias
from ..lease_intent.phrases import compile_rules, token_values
from ..lease_intent.service import parse_aliases, scoped_rules
from .contracts import ReleaseProbe

MAX_CHANGES = 64


def alias_key(alias):
    return (alias.scope, token_values(alias.source))


def describe(alias):
    return {'source': alias.source, 'target': alias.target, 'scope': alias.scope, 'priority': alias.priority}


def merged(current, changes):
    # The approved changes replace any current alias with the same scoped source.
    replaced = {alias_key(alias) for alias in changes}
    kept = [alias for alias in current if alias_key(alias) not in replaced]
    return compile_rules(tuple(kept) + tuple(changes))


class LexiconReleaseGate:
    """Go-live acceptance for lexicon edition batches.

    A batch proposes the next lexicon edition. The same probe conversations
    (首问 followed by 续问) are replayed read-only against the live catalog:
    once with the current lexicon, once with the full batch, and once per new
    alias. An alias that makes a previously presented rentable space disappear
    is held for regression; an alias whose split would send a 续问 to a space
    that is neither the baseline nor the full-batch result is held with its
    conversation group. Everything else may catch the schedule.
    """

    def __init__(self, settings, shadow, clock):
        self.settings = settings
        self.shadow = shadow
        self.clock = clock

    def review(self, journal, lease_record_form):
        now = self.clock()
        batch = key(lease_record_form.get('batch'), 'batch')
        expected = whole(lease_record_form.get('expected_generation'), 'expected_generation')
        aliases, rejects = parse_aliases(lease_record_form.get('entries'))
        if not aliases:
            raise Problem('empty_lexicon', 'no usable rules were supplied')
        probes = [ReleaseProbe.read(item) for item in many(lease_record_form.get('probes'), 'probes', 100)]
        if not probes:
            raise Problem('empty_probes', 'acceptance requires at least one probe conversation')
        names = [probe.conversation for probe in probes]
        if len(set(names)) != len(names):
            raise Problem('duplicate_conversation', 'probe conversations must be unique')
        head = journal.edition('lexicon')
        binding = self.binding(journal, now, head)
        digest = fingerprint({'entries': lease_record_form.get('entries'), 'probes': lease_record_form.get('probes')})
        prior = journal.release_batch(batch)
        if prior is not None:
            if prior['payload'] != digest:
                raise Problem('batch_conflict', 'batch id is already used with different entries or probes', 409)
            if prior['released'] is not None:
                raise Problem('batch_already_released', 'a released batch cannot be assessed again', 409)
        if head.generation != expected:
            raise Problem('stale_generation', f'lexicon head is {head.generation}', 409)
        if prior is not None and prior['assessment']['binding'] == binding:
            return prior['assessment']
        current = tuple(LeaseIntentAlias(**row) for row in head.value or ())
        proposed = compile_rules(aliases)
        current_map = {alias_key(alias): alias for alias in current}
        proposed_map = {alias_key(alias): alias for alias in proposed}
        if current_map.keys() - proposed_map.keys():
            raise Problem('batch_not_additive', 'a release batch cannot retire existing aliases', 409)
        changes = [alias for signature, alias in sorted(proposed_map.items())
                   if signature not in current_map or current_map[signature] != alias]
        if not changes:
            raise Problem('no_alias_changes', 'the batch adds no new aliases', 409)
        if len(changes) > MAX_CHANGES:
            raise Problem('too_many_changes', f'a release batch supports at most {MAX_CHANGES} new aliases')
        assessment = self.assess(journal, now, batch, binding, head, current, changes, proposed, probes, rejects)
        journal.save_release_batch(batch, digest, assessment)
        return assessment

    def release(self, journal, lease_record_form):
        batch = key(lease_record_form.get('batch'), 'batch')
        effective = whole(lease_record_form.get('effective_at'), 'effective_at')
        record = journal.release_batch(batch)
        if record is None:
            raise Problem('batch_missing', 'no acceptance record for this batch', 404)
        prior = record['released']
        if prior is not None:
            if prior['effective_at'] != effective:
                raise Problem('release_conflict', 'the batch was already released with another effective time', 409)
            return prior | {'duplicate': True}
        assessment = record['assessment']
        head = journal.edition('lexicon')
        if assessment['binding'] != self.binding(journal, self.clock(), head):
            raise Problem('assessment_stale', 'upstream editions changed since acceptance; review again before release', 409)
        if not assessment['approved']:
            raise Problem('nothing_to_release', 'no alias cleared acceptance', 409)
        edition = journal.append('lexicon', head.generation, effective, assessment['edition_entries'])
        result = {'batch': batch, 'edition': edition.marker, 'effective_at': effective,
                  'released': assessment['approved'], 'held': assessment['held'], 'duplicate': False}
        journal.mark_released(batch, result)
        return result

    def binding(self, journal, now, head):
        return {'lexicon': head.marker,
                'catalog': journal.edition('catalog', at=now).marker,
                'restrictions': journal.edition('restrictions', at=now).marker,
                'observations': journal.edition('observations', at=now).marker}

    def candidate(self, head, now, value):
        return Edition('lexicon', head.generation + 1, now, fingerprint(encoded(value)), value)

    def run(self, journal, probes, edition):
        outcomes = {}
        for probe in probes:
            memory = ()
            turns = []
            for index, case in enumerate(probe.turns):
                request = dict(case, subject=probe.conversation, request_id=f'{probe.conversation}#{index + 1}')
                request.setdefault('limit', self.settings['display_limit'])
                try:
                    inquiry, presented = self.shadow(journal, request, memory, edition)
                except Problem as error:
                    raise Problem('invalid_probe', f'{probe.conversation} turn {index + 1}: {error}') from error
                turns.append((inquiry, presented))
                memory = tuple(dict.fromkeys(inquiry.terms + inquiry.context_terms))[:32]
            outcomes[probe.conversation] = turns
        return outcomes

    def fired(self, inquiry, value, scope, index):
        rules = scoped_rules(value, scope)
        found = set()
        for signature in inquiry.fired:
            alias = rules.get(signature)
            if alias is not None and alias_key(alias) in index:
                found.add(index[alias_key(alias)])
        return found

    def assess(self, journal, now, batch, binding, head, current, changes, proposed, probes, rejects):
        index = {alias_key(alias): position for position, alias in enumerate(changes)}
        full_value = [asdict(alias) for alias in proposed]
        baseline = self.run(journal, probes, head)
        full = self.run(journal, probes, self.candidate(head, now, full_value))
        # Regression: a new alias must not make a previously presented space disappear.
        culprits = set()
        singles = {}
        for position, alias in enumerate(changes):
            value = [asdict(item) for item in merged(current, (alias,))]
            singles[position] = self.run(journal, probes, self.candidate(head, now, value))
        for probe in probes:
            name = probe.conversation
            for turn in range(len(probe.turns)):
                lost = set(baseline[name][turn][1]) - set(full[name][turn][1])
                if not lost:
                    continue
                direct = {position for position, runs in singles.items()
                          if set(baseline[name][turn][1]) - set(runs[name][turn][1])}
                if direct:
                    culprits |= direct
                else:
                    # Only the combination explains the loss: hold every alias the conversation fires.
                    for (inquiry, _), case in zip(full[name], probe.turns):
                        culprits |= self.fired(inquiry, full_value, case.get('scope', '*'), index)
        approved = set(range(len(changes))) - culprits
        reasons = {position: 'regression' for position in sorted(culprits)}
        # Split safety: a 续问 must land on the baseline or the full-batch space, never a third one.
        while True:
            active = [changes[position] for position in sorted(approved)]
            value = [asdict(item) for item in merged(current, active)]
            partial = self.run(journal, probes, self.candidate(head, now, value))
            offenders = set()
            for probe in probes:
                name = probe.conversation
                bad = False
                for turn in range(len(probe.turns)):
                    before = set(baseline[name][turn][1])
                    intended = set(full[name][turn][1])
                    offered = set(partial[name][turn][1])
                    if turn == 0:
                        bad = bad or not before <= offered
                    else:
                        bad = bad or (offered != before and offered != intended)
                if bad:
                    # A conversation can only misbehave where an approved alias fired.
                    for (inquiry, _), case in zip(partial[name], probe.turns):
                        offenders |= self.fired(inquiry, value, case.get('scope', '*'), index)
            offenders &= approved
            if not offenders:
                break
            approved -= offenders
            for position in sorted(offenders):
                reasons[position] = 'follow_up_mismatch'
        units = self.coupling(changes, index, probes, baseline, full, full_value)
        approved_aliases = [changes[position] for position in sorted(approved)]
        report = []
        for probe in probes:
            name = probe.conversation
            turns = []
            for turn in range(len(probe.turns)):
                before = sorted(baseline[name][turn][1])
                intended = sorted(full[name][turn][1])
                inquiry = full[name][turn][0]
                effect = 'unchanged' if before == intended else ('lost' if set(before) - set(intended) else 'added')
                turns.append({'turn': turn + 1, 'baseline': before, 'full': intended,
                              'approved': sorted(partial[name][turn][1]), 'effect': effect,
                              'fired': [describe(changes[i]) for i in sorted(
                                  self.fired(inquiry, full_value, probe.turns[turn].get('scope', '*'), index))]})
            report.append({'conversation': name, 'turns': turns})
        return {'batch': batch, 'assessed_at': now, 'binding': binding,
                'as_submitted': not reasons, 'outcome': 'ready' if approved else 'held',
                'approved': [describe(alias) for alias in approved_aliases],
                'held': [{'alias': describe(changes[position]), 'reason': reasons[position]}
                         for position in sorted(reasons)],
                'units': units,
                'edition_entries': [asdict(item) for item in merged(current, approved_aliases)],
                'probes': report, 'rejected': rejects}

    def coupling(self, changes, index, probes, baseline, full, full_value):
        # Aliases co-fired in a conversation whose 续问 changes under the full batch
        # only keep their validated behavior when they ship together.
        parent = list(range(len(changes)))

        def find(position):
            while parent[position] != position:
                parent[position] = parent[parent[position]]
                position = parent[position]
            return position

        def union(left, right):
            left, right = find(left), find(right)
            if left != right:
                parent[max(left, right)] = min(left, right)

        for probe in probes:
            name = probe.conversation
            linked = any(set(baseline[name][turn][1]) != set(full[name][turn][1])
                         for turn in range(1, len(probe.turns)))
            if not linked:
                continue
            fired_here = set()
            for (inquiry, _), case in zip(full[name], probe.turns):
                fired_here |= self.fired(inquiry, full_value, case.get('scope', '*'), index)
            fired_here = sorted(fired_here)
            for position in fired_here[1:]:
                union(fired_here[0], position)
        groups = {}
        for position in range(len(changes)):
            groups.setdefault(find(position), []).append(position)
        units = [[describe(changes[position]) for position in members]
                 for members in groups.values() if len(members) > 1]
        return sorted(units, key=lambda unit: (unit[0]['source'], unit[0]['scope']))
