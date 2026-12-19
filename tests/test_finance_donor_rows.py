"""Which Schedule A rows count as a donor's own gift in the candidate donor list."""
from pipeline.stages.s2_finance import _is_donor
from services.campaign_finance.models import Contribution


def row(**kw):
    base = {"contributor_name": "DOE, JANE", "entity_type": "IND", "is_individual": True,
            "contribution_receipt_amount": 3300}
    return Contribution.model_validate({**base, **kw})


def test_person_counts_including_memo_redesignations():
    assert _is_donor(row())
    assert _is_donor(row(memo_code="X"))


def test_organization_giving_directly_counts_but_its_memo_total_does_not():
    assert _is_donor(row(contributor_name="SEMINOLE TRIBE OF FLORIDA", entity_type="ORG"))
    assert not _is_donor(row(contributor_name="SOME PARTNERSHIP LLP", entity_type="ORG", memo_code="X"))


def test_committees_and_conduits_never_count():
    assert not _is_donor(row(contributor_name="CLUB FOR GROWTH PAC", entity_type="PAC"))
    assert not _is_donor(row(contributor_name="WINRED", entity_type="ORG"))
    assert not _is_donor(row(contributor_name="ACTBLUE", entity_type="IND"))


def test_rows_fec_does_not_count_are_skipped():
    assert not _is_donor(row(is_individual=False))
