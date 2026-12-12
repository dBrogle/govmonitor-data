"""Offline tests for the bills-of-concern tracker. Action texts are real Congress.gov wording."""

from services.watchlist.tracker import (
    dedupe_actions, derive_stage, recorded_votes, tally, track_bill,
)


def _a(text, date="2026-01-01", votes=None):
    return {"actionDate": date, "text": text, **({"recordedVotes": votes} if votes else {})}


def test_stage_introduced_and_referred():
    assert derive_stage([_a("Introduced in House")])["stage"] == "introduced"
    acts = [_a("Referred to the House Committee on Energy and Commerce."), _a("Introduced in House")]
    assert derive_stage(acts)["stage"] == "in_committee"


def test_stage_reported_by_committee():
    acts = [_a("Ordered to be Reported by the Yeas and Nays: 26 - 21."),
            _a("Referred to the House Committee on Energy and Commerce.")]
    assert derive_stage(acts)["stage"] == "reported"


def test_stage_one_chamber_then_both_then_law():
    house = [_a("On passage Passed by the Yeas and Nays: 215 - 214, 1 Present (Roll no. 145).")]
    assert derive_stage(house)["stage"] == "passed_house"
    both = house + [_a("Passed Senate with an amendment by Yea-Nay Vote. 51 - 50.")]
    assert derive_stage(both)["stage"] == "passed_both"
    law = both + [_a("Presented to President."), _a("Became Public Law No: 119-21.")]
    assert derive_stage(law)["stage"] == "became_law"


def test_a_failed_motion_is_not_passage():
    acts = [_a("On motion to recommit Failed by the Yeas and Nays: 212 - 216 (Roll no. 144).")]
    assert derive_stage(acts)["stage"] == "introduced"


def test_actions_are_deduped_across_source_systems():
    acts = [_a("Introduced in House", "2026-12-09"), _a("Introduced in House", "2026-12-09"),
            _a("Referred to the House Committee on Energy and Commerce.", "2026-12-09")]
    assert len(dedupe_actions(acts)) == 2


def test_roll_calls_are_unique_and_keep_the_chamber_wording():
    rv = [{"chamber": "House", "sessionNumber": 1, "rollNumber": 145, "date": "2025-05-22T10:00:00Z"}]
    acts = [_a("Passed/agreed to in House: On passage Passed by the Yeas and Nays: 215 - 214", votes=rv),
            _a("On passage Passed by the Yeas and Nays: 215 - 214", votes=rv)]
    votes = recorded_votes(acts)
    assert len(votes) == 1
    assert votes[0]["description"].startswith("On passage")
    assert votes[0]["date"] == "2025-05-22"


def test_tally_splits_by_party():
    t = tally([{"party": "R", "position": "Yea"}, {"party": "R", "position": "Nay"},
               {"party": "D", "position": "Aye"}, {"party": "D", "position": "Not Voting"}])
    assert t["total"] == {"yea": 2, "nay": 1, "present": 0, "not_voting": 1}
    assert t["by_party"]["D"]["yea"] == 1


def test_track_bill_assembles_sponsors_and_house_positions():
    rv = [{"chamber": "House", "sessionNumber": 2, "rollNumber": 7, "date": "2026-12-20T10:00:00Z"}]
    senate = [{"chamber": "Senate", "sessionNumber": 2, "rollNumber": 9, "date": "2026-12-21T10:00:00Z"}]
    responses = {
        "bill/119/hr/1": {"bill": {
            "title": "A bill", "introducedDate": "2026-12-09", "originChamber": "House",
            "legislationUrl": "https://www.congress.gov/bill/119th-congress/house-bill/1",
            "latestAction": {"actionDate": "2026-12-21", "text": "Passed Senate"},
            "sponsors": [{"bioguideId": "G000583", "firstName": "Josh", "lastName": "Gottheimer",
                          "party": "D", "state": "NJ", "district": 5}]}},
        "bill/119/hr/1/actions": {"actions": [
            _a("On passage Passed by the Yeas and Nays: 2 - 1", "2026-12-20", rv),
            _a("Passed Senate by Yea-Nay Vote. 60 - 40.", "2026-12-21", senate)]},
        "bill/119/hr/1/cosponsors": {"cosponsors": [
            {"bioguideId": "M001194", "firstName": "John", "lastName": "Moolenaar", "party": "R",
             "state": "MI", "district": 2, "sponsorshipDate": "2026-12-09", "isOriginalCosponsor": True}]},
        "bill/119/hr/1/committees": {"committees": [{"name": "Energy and Commerce Committee"}]},
        "house-vote/119/2/7/members": {"houseRollCallVoteMemberVotes": {
            "voteQuestion": "On Passage", "result": "Passed",
            "results": [{"bioguideID": "G000583", "firstName": "Josh", "lastName": "Gottheimer",
                         "voteParty": "D", "voteState": "NJ", "voteCast": "Yea"}]}},
    }
    bill = track_bill(lambda e, p: responses[e], {"congress": 119, "type": "hr", "number": 1})

    assert bill["id"] == "119_HR_1"
    assert bill["status"]["stage"] == "passed_both"
    assert bill["cosponsors"][0]["is_original"] is True
    house = next(v for v in bill["votes"] if v["chamber"] == "House")
    assert house["result"] == "Passed" and house["tally"]["total"]["yea"] == 1
    # Member-level Senate votes are not published by Congress.gov; the roll call is still listed.
    senate_vote = next(v for v in bill["votes"] if v["chamber"] == "Senate")
    assert senate_vote["positions"] is None
