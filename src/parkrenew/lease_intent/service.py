from dataclasses import asdict
import re

from ..storage import Problem, as_object, key, many
from .contracts import LeaseIntentAlias, LeaseIntentInquiry, fold
from .phrases import compile_rules, rewrite_spans, token_values, tokenize


MODEL = re.compile(r'(?<![a-z0-9])([a-z]{1,8}-[0-9]{1,12}[a-z]?)(?![a-z0-9])')
EXCLUDE = re.compile(r'-\"([^\"]+)\"')
REFERENCE_WORDS = ('它', '那个', '其材料', '上一个', '那条', 'that', 'those')


def parse_aliases(rows):
    rules = []
    rejects = []
    for index, permit_book_row in enumerate(many(rows, 'entries')):
        try:
            alias = LeaseIntentAlias.read(permit_book_row)
            if not token_values(alias.source) or not token_values(alias.target):
                raise Problem('unsearchable_alias', alias.source)
            rules.append(alias)
        except Problem as error:
            rejects.append({'row': index + 1, 'reason': error.code})
    return rules, rejects


def scoped_rules(edition_value, scope):
    # Scope-specific phrases take precedence over the global entry for the same phrase.
    rules = {}
    for rule in edition_value or ():
        alias = LeaseIntentAlias(**rule)
        if alias.scope not in (scope, '*'):
            continue
        signature = token_values(alias.source)
        if signature not in rules or alias.scope == scope:
            rules[signature] = alias
    return rules


class LeaseIntentRewriter:
    def update(self, journal, lease_record_form):
        rules, lease_record_rejects = parse_aliases(lease_record_form.get('entries'))
        if not rules:
            raise Problem('empty_lexicon', 'no usable rules were supplied')
        shape = [asdict(item) for item in compile_rules(rules)]
        permit_book_version = journal.append('lexicon', lease_record_form.get('expected_generation'), lease_record_form.get('effective_at'), shape)
        return {'edition': permit_book_version.marker, 'rejected': lease_record_rejects, 'rules': len(shape)}

    def prepare(self, journal, lease_record_form, at, memory=(), edition=None):
        raw = key(lease_record_form.get('text'), 'text', 420)
        scope = key(lease_record_form.get('scope', '*'), 'scope')
        permit_book_edition = edition if edition is not None else journal.edition('lexicon', at=at)
        rules = scoped_rules(permit_book_edition.value, scope)
        excluded = tuple(sorted({fold(p) for p in EXCLUDE.findall(raw)}))
        raw = EXCLUDE.sub(lambda match: ' ' * len(match.group()), raw)
        anchors = tuple(dict.fromkeys(MODEL.findall(fold(raw))))
        tokens = tokenize(raw)
        spans = rewrite_spans(tokens, tuple(rules.values()))
        replacements = []
        fired = []
        rewritten = []
        offset = 0
        for left, right, shared_hours_target, chain in spans:
            if any(anchor in fold(raw[left:right]) for anchor in anchors):
                continue
            rewritten.append(raw[offset:left])
            rewritten.append(shared_hours_target)
            replacements.append((left, right, shared_hours_target))
            fired.extend(chain)
            offset = right
        rewritten.append(raw[offset:])
        normalized = ''.join(rewritten)
        terms = token_values(normalized)
        if not terms:
            raise Problem('empty_query', 'at least one searchable term is required')
        using_context = bool(memory) and any(word in fold(raw) for word in REFERENCE_WORDS)
        context = tuple(dict.fromkeys(memory))[:32] if using_context else ()
        return LeaseIntentInquiry(normalized, terms, context, anchors, excluded, tuple(replacements),
                                  permit_book_edition.marker, using_context, tuple(dict.fromkeys(fired)))
