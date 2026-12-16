# DeepArk Topic Context v0.2.0

Status: v0.2.0 is pending review. See docs/OPERATIONS.md for the deployed version.
Production configuration controls activation and authorized groups.
Target: AstrBot 4.29.3 / Python 3.12.15.

## Behavior

The semantic classifier labels bounded batches as main, candidate, aside or noise.
Only validated responses for observed message IDs can update state. Topic labels
are model hypotheses, not facts. New topics normally require 3 supporting messages
from at least 2 people, or 4 from one person, within a 120-second evidence window
and at least 60% of the last 6 classifications. Busy main discussions require one
additional supporting message. A candidate label expires when its last supporting
vote leaves either window. The message can still be used as an aside or an explicit
request while it remains in context. Only current supporting votes enter the
new main thread when a switch is confirmed. A single explicit mention does not
switch topics.

Main-topic participant count and message rate determine a heuristic idle tolerance
(90-900 seconds), context text budget (1200-6000 characters), and aside allocation.
These are bounded heuristics, not statistically calibrated duration predictions.
Short asides remain in a reserved part of the context; explicit requests get first
priority. Matching an earlier aside to the main discussion is the classifier's job.

The topic cache applies the companion sensitive-text rules before accepting a message.
Per-message input is capped at 1000 characters; at most 96 messages per session,
8 pending messages per classifier call from the evidence window, and 16 recent
classified context messages.
Overflow pending messages become asides rather than being replayed as old switches.
The cache has a configurable LRU bound (default 64, hard maximum 256 sessions) and
lazy expiry after 30 idle minutes. Nothing is persisted; restart loses this cache.

Classifier calls use an explicitly configured provider, at most once per 10 seconds
per group by default, 60/hour per group and a hard global 120/hour. Calls may start back-to-back across different groups within a burst of three.
Group and global budgets both refill steadily (defaults: one call per 60 and
30 seconds respectively) and enforce their rolling hourly caps. The group gap
still applies within a burst. Groups eligible for their own budget share global
slots in order of first waiting request. A later arrival may use spare capacity
when earlier waiters have had no eligible demand for 15 seconds. A group can
return to its previous place within two minutes. When recent pending messages
can support a switch (at least two pending, or one with a live candidate),
the plugin retries after a short delay. Retries check permission again and obey
the same provider concurrency and quota limits. On expiry of the main topic,
the next message starts a fresh topic epoch and retains call history. Results from
older epochs are discarded. Two calls can run concurrently, each with a five-second
timeout. The message handler queues classification without waiting for the model.
A timeout or invalid result can be retried while pending evidence is fresh and
the existing limits permit a call.
No classifier calls occur with default settings. Enabled real use can incur model
costs; this delivery only tests a fake provider. Semantic accuracy needs separately
agreed model evaluation; fake-provider tests verify mechanics, not model accuracy.

## Image messages

Image support was deployed on 2026-12-02 from `1371a08` with an empty image
provider ID. Set the optional image_provider_id to a vision-capable provider. The default empty value keeps the text-only behavior. The topic
classifier continues to use classifier_provider_id, which can be a text model.

In an authorized group, the plugin asks the vision provider for a short
description of visible subjects and relevant readable text. It uses up to two
top-level images per message, each at most 4 MiB, from local files already
prepared by AstrBot. The vision request has a five-second timeout, two global
concurrent slots, and a separate quota ledger using the classifier's configured
group interval and hourly limit and the same 120/hour global cap. Unavailable
images, exhausted quotas, empty descriptions or provider failures fall back to
any original text in the message.

Both image-only messages and captions with images can contribute one message
to topic evidence, including asides. The cache uses the SDK event creation
time, before media preprocessing, to order messages. An older image whose
preprocessing finishes after newer messages were classified stays as context. Companion
evaluates the triggering image description with the same participation rules
and quotas as text. Requests with only the current image use AstrBot's native
image handling and configured tools. Requests enriched with topic history use
the same execution checks as text requests.

The configured vision provider receives the image itself. Captions screened as
sensitive before recognition are not submitted. The plugin screens returned
descriptions before caching them. Raw images and descriptions are not stored
in the plugin's database. The topic cache retains the description in memory,
and companion records only a [图片] marker in its normal history for a recognized
image without a caption. An image event invalidated by a reset while awaiting
recognition cannot restore the caption to the companion's recent history.
Disabling the plugin, evicting its cache, or failing the authorization read
after image recognition lets a pending direct mention use the native reply path
without topic enrichment.

## Configuration and integration

`enabled=false`, `allowed_sessions=[]`, `classifier_provider_id=""` by default.
Enable only in an approved environment, supply exact group UMOs and the configured
classifier provider ID. AstrBot native group whitelist, provider, session and plugin
permissions must also allow access. Direct @/wake status is captured before
companion turns an unsolicited message into a wake event.

The bridge shares recent bot replies only after companion authorizes the group.
The optional companion bridge supplies dynamic context to participation decisions
and removes duplicate companion human-history injection when a topic snapshot is
available. Without the new plugin, without an established topic, or on bridge
failure, the original companion path remains. It does not alter companion budgets,
permission gates, bot-reply freshness checks, output checks, or outbound transport.
Enriched requests retain the tools already granted by AstrBot and companion.
Request-local copies check the topic epoch and effective group and session
permissions before invoking a handler, MCP call or dispatch. Both persona
allowlists and the default SDK proxy use a strict reader for registered tools.
It verifies the admin policy before and after session reads, checks preference
versions and requires the same active registration and plugin owner.
MCP tools require a live registry match even when they have no plugin module.
Tool denial still runs the session check so withdrawn history is scrubbed
before the tool loop submits its result to the model.
For requests enriched with topic history, `skills_like` supplies the full
tool schema and matching instructions on the first call. This can increase
prompt size but avoids the SDK's unguarded parameter lookup. Requests without
topic history retain the configured schema mode.
Revalidate the private `_PermissionGuardedTool`, SharedPreferences overlay and
background executor interfaces when upgrading AstrBot. Background jobs are
checked at dispatch, entry, before and after conversation lookup, after
agent construction, at background tool invocation and before saving history.
The adapter uses the SDK persona's `safety_mode` setting. A rejected job
cannot start a new agent with old arguments. Reset or detected session
revocation replaces the injected block in the request and bound SDK system
message with an empty withdrawn aside. The foreground reply is suppressed.

If a running background agent detects session or source tool revocation at
send time, it may attempt **one plain-text send to the original session**.
Concurrent jobs from the same topic request share the allowance. A failed
send consumes it. The message can include previously authorized content.
Reset, explicit cancellation, deletion and permission read failures block
this exception. No other tools or history save are allowed after revocation.
This cannot recall data already sent to a provider or undo a running tool.
Review allowed write tools and this final-send policy before rollout.
When the current message is the only available context, the plugin skips
enrichment and preserves the configured tools.
Other plugins and SDK tool-call histories retain their own context ownership; this
plugin does not claim to bound the entire model request or all plugins' memory.

The final prompt adapts the response to the topic while preserving persona and
sender identity. It requests silence for unrelated unsolicited interruptions;
final language-model behavior is not a deterministic guarantee. Companion owns
send and participation decisions. Delayed classification
updates the cache for future replies. Successful AstrBot `/reset` and `/new`
commands clear the transient topic cache and cancel pending classifier work.
Companion clears the topic cache after a successful local `/deepark 忘记...`
deletion. A redirect to LivingMemory preserves the topic cache. Successful
SDK-authorized LivingMemory `forget <id>` or `reset` commands also clear the
cache, including when the command mentions the bot.
The LivingMemory 2.7.3 bridge confirms success against its loaded translator.
Failed commands and queries preserve the cache.
Requests can use new messages from the topic epoch observed on arrival.
A request skips topic enrichment if a reset replaces that epoch. Companion bot
replies staged for a request are used only for the specific cache version.
A revoked cache or a failed authorization check blocks topic-enriched responses.
Companion rechecks the topic epoch after its async checks and before reserving
reply quota or saving bot history. Follow-up and interjection decisions recheck
the observed epoch before waking the bot and before loading fallback history.
Late response and pre-send result hooks suppress replies invalidated by a
reset during other plugins' async work.

## Offline acceptance

From the checkout root using the isolated Python environment:

```sh
python3 -m unittest discover -s tests/unit -v
python -m unittest discover -s tests/integration -t . -v
git diff --check
```

The integration suite requires the real SDK but mocks providers and transport.
Do not start AstrBot, connect NapCat, mount production data, or copy credentials.
Use the synthetic replay tool described in docs/features/TOPIC_CONTEXT.md for
manual inspection. Record `git rev-parse HEAD` with actual results.

## Adoption and rollback

User acceptance and code review precede merging and any separately authorized
release. The production topic directory is `astrbot_plugin_deepark_topic_context`.
The companion source change must come from the same reviewed commit.
Keep code/config backups separate from data. No database migration is introduced.
To disable image processing, clear the image provider ID. For a full rollback,
restore affected code and configuration from the release backup and retain the
chat database. A live image-model evaluation requires a separate verification window.
