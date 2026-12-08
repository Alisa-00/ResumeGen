"""
ats_online/
Online ATS checks behind an anonymizer (docs/plans/ats-online.md).

The user's resume never leaves the machine as typed. A check:
  1. anonymize.py / pii.py: an anonymized copy of the resume document's ``main``
     (same word lengths: names, places and employers replaced by stand-in words,
     other personal values letter by letter; personal data in free text found
     and replaced; dates and skills kept);
  2. outgoing.py: the copy the user reviews and edits (the document itself is
     never written);
  3. leak.py: a local search of everything outgoing for the original values;
  4. strategies/: pure code that builds each provider's one request and reads
     its one response (no I/O);
  5. transport.py: the ONLY module here that may touch the network: one HTTPS
     request per selected provider, after the user confirmed (Send);
  6. deanonymize.py: findings mapped back onto the real resume.

Every module except transport.py is offline (tests/test_ats.py scans imports;
tests/test_ats_online.py checks that only sync/client.py and transport.py
import network modules). Settings live per machine in
~/.resumegen_ats_online.json (config.py), off by default, never synced.
"""
