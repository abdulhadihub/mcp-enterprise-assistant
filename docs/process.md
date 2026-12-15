# From agent traces to a process view

This is an extension of the reference implementation. It is not a reproduction of the original internship dashboards. It shows how the same traces used for debugging and cost tracking can become an event log for process analysis.

## Mapping

| Trace event | Event-log activity | Notes |
|---|---|---|
| `run_start` | `request_received` | Case start; the request is a case attribute |
| `tool_result` | `tool:<server>.<tool>` | One row per tool invocation; status is `ok` or `error` |
| `run_end` | `response_sent` | Status is `ok`, `max_steps` or `error` |

One assistant run is a case. The trace id is the case id, the user id is the resource, and case-level attributes (request, tokens, cost) are repeated on every row, which is the usual event-log shape.

```bash
python -m enterprise_assistant.cli process-log
```

Outputs:

- `runs/process_event_log.csv`
- `runs/process_summary.json`
- a console summary with case/variant counts and the most frequent transitions

Columns: `case_id, activity, timestamp, resource, status, duration_ms, error, case_request, run_status, prompt_tokens, completion_tokens, cost_usd`.

## What the log can answer

- **Variants.** Which paths do runs take? For example, "search CRM → list opportunities → read proposal → answer" versus a shorter path that stops after search.
- **Bottlenecks.** Which tool calls have the highest duration or error rate? The dashboard already aggregates this per tool; the event log lets a process miner connect it to the flow.
- **Rework.** Repeated relations such as search → list → search → get, or retries after an error. The current scripted plans do not retry, so a live model is needed to see this behaviour.
- **Denials.** `status=error` with an error field such as `not_found` shows where the model asked for something the user could not access.
- **Cost by path.** Case-level cost and tokens can be aggregated per variant, which is more useful than a single global average.
- **Automation rate.** If the case id were a real business case (invoice, ticket, order), the same log could compare assisted and unassisted paths.

## What it is not

- Cases are single assistant runs, not end-to-end business processes.
- There are no human activities or handoffs.
- There is no start/end pair per activity; duration is only recorded for tool calls.
- The timestamps are event completion times from a demo, not a production event stream.
- The current dataset is tiny and synthetic; it is useful to validate the mapping, not to draw process conclusions.

## Loading it in a process-mining tool

Any tool that understands case/activity/timestamp can read the CSV. For pm4py, rename the columns first:

```python
import pandas as pd

df = pd.read_csv("runs/process_event_log.csv", parse_dates=["timestamp"])
df = df.rename(
    columns={
        "case_id": "case:concept:name",
        "activity": "concept:name",
        "timestamp": "time:timestamp",
        "resource": "org:resource",
    }
)
df.to_csv("runs/pm4py_event_log.csv", index=False)
```

The same columns map directly to Celonis's case, activity and timestamp fields.

## What I would add next

- A business case id on every run (invoice, ticket, opportunity) so agent steps become part of the real process.
- Human approval events, so the log shows where a person had to intervene.
- A start/end pair per activity if the trace backend can emit spans.
- A comparison of the assisted process with the baseline process, to measure cycle time, rework and automation rate.
- A process-mining step that suggests which steps are worth automating next; that is the natural conversation between process intelligence and agentic systems.

The original internship produced traces and quality/cost dashboards. This export is how I would connect that data to the process layer.
