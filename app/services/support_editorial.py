"""Presentation signals for application/customer support; never candidate facts."""

import re

SUPPORT_FAMILIES = {'support', 'production_support', 'integration_support'}
_PARTNERS = re.compile(r'\b(?:partners?|customers?|clients?|partner\w*|klient\w*)\b', re.I)
_APPLICATION = re.compile(r'\b(?:application\w*|aplikacj\w*|software|oprogramowani\w*)\b', re.I)
_CASES = re.compile(r'\b(?:CRM|ticket\w*|cases?|Salesforce|Jira|escalat\w*|zgłosze\w*|eskalac\w*)\b', re.I)
_ANALYTICS = re.compile(r'\b(?:analytics|analy[sz]ing data|data analy[st]\w*|analy[st]\w* (?:software|applications?|tools?|systems?)'
                        r'|analiz\w* danych|analityczn\w*|SPSS|SAS)\b', re.I)
_ANALYTICS_PROJECT = re.compile(r'\b(?:machine learning|data (?:pipeline|analysis)|predictive models?|'
                                r'analiz\w* danych|pandas|scikit.learn)\b', re.I)
_SUPPORT_ACTION = re.compile(r'\b(?:support\w*|troublesh\w*|diagno[sz]\w*|help\w*|'
                             r'wsparci\w*|wspier\w*|obsług\w*)\b', re.I)
_CASE_ACTION = re.compile(r'\b(?:manag\w*|track\w*|record\w*|escalat\w*|'
                          r'rejestr\w*|prowadze\w*|eskal\w*)\b', re.I)


def support_signals(text):
    return {name for name, pattern in (('partners', _PARTNERS), ('applications', _APPLICATION), ('cases', _CASES))
            if pattern.search(text)}


def customer_application_support(focus):
    return (focus.family in SUPPORT_FAMILIES and focus.evidence_led
            and {'partners', 'applications'} <= support_signals(' '.join(focus.duties)))


def support_duty_overlap(focus, text):
    """Rank documented activities across languages, never as proof of skill."""
    signals = support_signals(text) & support_signals(' '.join(focus.duties))
    remit = len(signals & {'partners', 'applications'}) if _SUPPORT_ACTION.search(text) else 0
    cases = int('cases' in signals and bool(_CASE_ACTION.search(text)))
    return remit + cases


def relevant_analytics_project(focus, text, units):
    return (customer_application_support(focus) and _ANALYTICS_PROJECT.search(text)
            and any(unit.category in {'mandatory', 'preferred', 'responsibility'} and not unit.uncertain
                    and _ANALYTICS.search(unit.name) for unit in units))
