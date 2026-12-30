# rarebit-one/.github

Org-level GitHub configuration and reusable workflows for the rarebit-one organization.

## Choosing a runner

Every workflow with a `runner-label` input accepts a single label such as
`ubuntu-24.04` or a JSON array encoded as a string, including
`reusable-branch-promote.yml`. A runner must match all labels in the array.

Except in `reusable-branch-promote.yml`, workflows call `fromJSON` when the
input contains both an opening bracket (`[`) and a double quote (`"`).
Use a JSON array of label strings, either compact (`["a","b"]`) or spaced
(`[ "a", "b" ]`). JSON whitespace is allowed inside and around the array,
including a trailing newline. All other inputs pass through unchanged,
including `[gpu]`, `gpu[1]`, empty strings and whitespace-only strings.
Branch promotion still parses any input starting with `[`.

```yaml
with:
  runner-label: '["jdb","linux"]'
```

Omit the input for `ubuntu-latest`. Public repositories should keep that
default. In gem CI only `lint` and `test-matrix` use the input. In weekly
maintenance all three jobs share the selection, so a pool outage can also
prevent failure alerts.

## Cognition operating standard

This org's cognition / `-ops` repos follow the cross-org standard (mirrors
sidekick-labs/octo-brain DEC-OCTO-0003 + DEC-OCTO-0004):

- **Sensors/actuators on an issue spine.** Sensors emit GitHub issues for *actionable*
  findings; actuators start from an issue and end in an output (PR / bucket artifact).
  Pure information (digests, reports) → the run summary, a Spaces bucket or the HQ
  feeds, not a PR and not Slack.
- **Slack is for interrupts.** Routine beat narration (start → progress → outcome
  threads, weekly digests) was retired on 2026-11-26; the HQ dashboard carries that
  picture. What still posts: incidents, and the release threads of the shared
  reusable workflows other orgs call. Deterministic steps post; the agent never holds
  the token.
- **Channels** (one shared "Sidekick Brains" workspace + bot; named-slot config,
  blank slot = fail-soft skip):
  - `#danger-room` — big incidents + playbook-runner
  - `#releases` — web/mobile releases
  `#ops` is NOT a channel — the `-ops` namespace is reserved for domains. Domain beats
  (finance / delivery / household / library) are unrouted pending their own channels.
- **Scheduling.** Posting beats fire **Mon–Fri** (morning, SGT); **SRE real-time monitors
  (health-sweep, sentry-sweep) fire daily, 7 days**. Non-posting infra is exempt.
- **Review coverage.** Every repo carries `claude-code-review`.

## Licence

Copyright (c) 2026 Rarebit One. Licensed under the [MIT License](LICENSE). That covers the reusable workflows, composite actions and scripts here, which other repositories and organisations call.
