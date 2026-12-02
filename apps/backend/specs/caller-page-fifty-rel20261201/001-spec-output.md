# Caller refresh candidate pagination

Set the candidate repository implementation and protocol default page limit to50. Preserve filtering, validation and keyset ordering. Verify55 eligible rows produce50+5 without duplicates. Corporate adoption explicitly requests50 and paces full pages with a two-second interruptible wait; no public queue or dependency changes are required.

Run affected repository tests, static checks and CI. Target authoritative GitHub REL20261201 with one commit; do not merge or deploy. Constants/signature defaults do not warrant new runtime log noise; existing Caller scan logs remain authoritative.
