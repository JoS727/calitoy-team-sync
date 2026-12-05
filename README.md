# Calitoy team-sync

Makes the **SuperComputer** and the **OVH VPS (core8)** run as one team by reconciling, every day, what each machine is running — and surfacing **what one side has that the other doesn't know about**. Nothing stays hidden or lost.

## What a run does

1. Inventories this SuperComputer: running app services, public hostnames, nginx domains, project dirs + git remotes, listening ports.
2. Writes `manifests/supercomputer_inventory.json`.
3. **Two-way exchange with core8** over SSH: pushes our manifest to `core8:/root/team-sync/incoming/`, runs `core8_inventory.sh` on core8, and pulls its manifest back.
4. Builds the combined **single-team board** (`manifests/combined_board.json` + `manifests/SINGLE_TEAM_BOARD.md`), including a **gaps** section.
5. Publishes the board to GitHub (`TEAM_REPO`) so both teams always see the current state.

## Schedule (the cron)

Installed as a systemd timer (runs daily at 08:00 UTC + 5 min after every boot):

```bash
sudo ln -sf /home/ubuntu/team-sync/deploy/team-sync.service /etc/systemd/system/team-sync.service
sudo ln -sf /home/ubuntu/team-sync/deploy/team-sync.timer   /etc/systemd/system/team-sync.timer
sudo systemctl daemon-reload && sudo systemctl enable --now team-sync.timer
sudo systemctl start team-sync.service   # run once now
journalctl -u team-sync.service -n 40 --no-pager
```

## Connecting core8 (OVH team's side)

The exchange needs (a) the SuperComputer's SSH key authorized on core8 and (b) `core8_inventory.sh` present on core8:

```bash
# from the SuperComputer, once the key is authorized on core8:
scp -i ~/.ssh/core8 /home/ubuntu/team-sync/core8_inventory.sh root@40.160.137.11:/root/team-sync/core8_inventory.sh
ssh -n -i ~/.ssh/core8 root@40.160.137.11 'chmod +x /root/team-sync/core8_inventory.sh'
```

Until then the board still generates with the SuperComputer side and records the exchange as not-yet-reachable (the gap is visible, never silent). All connection settings live in `config.env` — edit there, no code changes.
