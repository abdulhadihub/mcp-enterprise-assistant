# Process export

```bash
python -m enterprise_assistant.cli process-log
```

Each run becomes one case. The case id is the run id. The user is the resource. The CSV has these activities:

- `request_received`
- `tool:<server>.<tool>`
- `approval_proposed`, `approval_executed`, `approval_rejected`, `approval_failed`
- `response_sent`

The command writes `runs/process_event_log.csv` and `runs/process_summary.json`. The summary shows cases, activities, variants and top transitions.

The log works in Celonis, pm4py and ProM after column rename to the tool's format. It is a small extension for process analysis. It is not a full business process log.
