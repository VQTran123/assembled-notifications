# Instructions

## Overview

This take-home is meant to give you space to show how you'd approach a real Assembled product problem.

AI use is allowed and encouraged. We're trying to simulate what it would look like for you to be writing production code at Assembled. Please note briefly in your writeup which AI tools you used and how as we care about your judgment with these tools, not whether you avoided them.

The prompt is intentionally somewhat vague. We want to see where you go with it. A big part of what makes great engineers at Assembled is how they take problems and solve them when there's ambiguity.

We'd rather see a smaller, sharper system than a sprawling, half-finished one. Scope ruthlessly and explain your choices.

## How we'll evaluate you

We're looking at four things:

- **Product thinking and scope.** How did you think through what to build and what to leave out? Are the tradeoffs clearly reasoned? Would a real customer support team actually use this? Is it simple and easy to use?

- **Systems design.** Does this system make sense as something that could scale to thousands of customers and millions of events per day? Are the data model and module boundaries sensible?

- **Code quality.** How did you make this maintainable into the future? What abstractions, APIs, database schemas did you use? What did you choose to test, and how?

- **Taste and judgment with AI.** Where did you reach for AI, and where did you not? How did you verify what it produced?

## Context

Assembled is a platform for contact center operations. Customer support agents work scheduled shifts answering tickets across queues (e.g., “refunds”, "billing", "tier 2 support"). Operations managers oversee hundreds (sometimes thousands) of agents and need to react quickly when things go wrong during the day. This is especially acute if a queue is backing up, an agent went on an unscheduled break, or volume is way higher than forecasted.

A glossary of terms you'll see in the data:

- **Queue.** A logical bucket of issues, usually by topic or skill. Each queue has a predefined SLA e.g., "all refund tickets will be answered within 2 hours" or “all urgent requests will be answered within 5 minutes”

- **SLA.** The deadline a queue promises for answering a ticket (sla_target_sec). Each snapshot reports the oldest ticket's wait time (longest_wait_sec): when that exceeds the deadline, the SLA is breached; as it nears the deadline, the SLA is at risk.

- **Agent state.** What an agent is currently doing: available, on_call, on_break, in_meeting, offline, etc.

- **Adherence.** Whether an agent is doing what they're scheduled to be doing right now. (Scheduled to be available but currently in a meeting = out of adherence.)

- **Forecast.** A prediction of how many issues a queue will see in some upcoming window.

That is all the domain knowledge you need.

## The problem

Build an intraday notification system.

Support teams need to know when things are happening during the day, and different people on the team care about different things. An agent might want a heads-up when they've drifted out of adherence so they can get back on track. A team lead might want to know the moment a queue starts breaching SLA. A head of support might only want a summary unless something is genuinely on fire.

The heart of the system is **rule configuration**. End users should be able to set up the notifications that make sense for them (e.g. "notify me when I've been out of adherence for more than ten minutes," "tell me when the billing queue has more than 20 tickets waiting," "ping me if any of my agents has been on a single call for over 45 minutes”). Your job is to figure out what that experience looks like, how rules get evaluated against a live stream of events, and how notifications reach the right person at the right time without becoming noise.

Who exactly you build for and what that experience looks like is part of the product decision. Agents, team leads, heads of support: pick the audiences that make the most sense and justify it.

## Sample data

We've attached events.jsonl to the email with this prompt, it’s roughly 100 events covering about 90 minutes of a busy morning across three queues (billing, tier_2, vip) and 8 agents.

The feed contains three event types: queue_snapshot (queue state on a cadence), agent_state_change (agent transitions, with the duration of the previous state), and adherence_check (periodic scheduled-vs-actual comparison per agent).

Here are the schemas for those events:

```
// Queue snapshot — emitted ~every 30 seconds, per queue
{
  "event_id": "evt_01HXYZ...",
  "ts": "2026-05-26T14:03:12Z",
  "type": "queue_snapshot",
  "queue_id": "billing",
  "tickets_waiting": 23,
  "longest_wait_sec": 480,
  "sla_target_sec": 120,
  "agents_available": 4,
  "agents_on_call": 12,
  "volume_last_15m": 78,
  "volume_forecast_next_15m": 50
}

// Agent state change — emitted on transition
{
  "event_id": "evt_01HXYZ...",
  "ts": "2026-05-26T14:03:14Z",
  "type": "agent_state_change",
  "agent_id": "a_42",
  "queue_ids": ["billing", "tier_2"],
  "previous_state": "on_call",
  "previous_state_duration_sec": 2700,
  "new_state": "on_break"
}

// Adherence check — emitted ~every 60 seconds, per agent
{
  "event_id": "evt_01HXYZ...",
  "ts": "2026-05-26T14:03:21Z",
  "type": "adherence_check",
  "agent_id": "a_19",
  "queue_ids": ["billing"],
  "scheduled_state": "available",
  "actual_state": "in_meeting",
  "in_violation": true,
  "violation_started_at": "2026-05-26T13:51:21Z"
}
```

## Out of scope

To keep the problem tight, please assume these are solved:

- **Real Slack / email / push delivery.** Use a fake/stub implementation: we care about the routing logic, not the integrations. That said, we do want to actually see notifications when we run your system, so wire your stub to something visible: print to the console, write to a log file, or expose a small /notifications endpoint or page that lists recent notifications. Whatever's easiest for you that makes it obvious the right things are firing for the right reasons.

- **Authentication, authorization, and multi-tenancy plumbing.** You don’t have to worry about anything related to logging in or dealing with multiple organizations.

- **Production deployment, CI/CD, infra-as-code.** You don't need to worry about these.

