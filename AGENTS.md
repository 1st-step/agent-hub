# Agent Hub

Use Python 3.12+ on Linux. Run `python3 -B -m unittest discover -s tests` and `./hubctl install --dry-run` before submitting. The tests use temporary data and loopback sockets. Install restic for the backup round trip.

Keep the public tree independent of personal accounts. Use synthetic fixtures only. Never commit data exports, access URLs, client profiles, or private dashboard code. The files sent to the guest are enumerated in `hub/incus.py`. Check both a fresh offline install and a restore in a different guest for changes to this boundary.
