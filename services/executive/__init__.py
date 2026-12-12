"""Executive branch promise-ledger services.

DELIBERATELY ISOLATED from `services/congress/`: nothing in this package may import from it.
The congressional pipeline compares stated *stance axes* to votes; this one compares specific
*campaign commitments* to *acts taken in office*. They are different problems with different
vocabularies, and sharing types would couple two things that will drift apart.
"""
