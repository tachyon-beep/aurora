# Prompt reuse in the four-agent Aurora run

The first 550 recorded core requests in this sample had a **measured cached
input share of 85.50%**. Replaying the same work through the revised request builder
projects **93.09%**. The projected reduction in uncached input is 35%, even though
retaining more context increases total input by 36%. The four running agents used
the original builder throughout. These estimates need confirmation in a fresh run.

| Agent | Calls | Measured share | Projected share | Measured uncached | Projected uncached |
| --- | ---: | ---: | ---: | ---: | ---: |
| 01 · Astra High | 140 | 75.98% | 95.87% | 539,967 | 120,881 |
| 02 · Terra Medium | 308 | 86.40% | 92.41% | 1,619,529 | 1,261,047 |
| 03 · Terra High | 52 | 97.21% | 97.21% | 12,734 | 12,734 |
| 04 · Terra XHigh | 50 | 95.40% | 95.40% | 24,855 | 24,855 |
| Fleet | 550 | 85.50% | 93.09% | 2,197,085 | 1,419,517 |

## What changed

The old duplicate handling rewrote the first copy of an output when the same tool
returned it again. That changed an earlier part of the prompt in 19 full misses
for Astra alone. The new view keeps the first complete copy in the actual send
window and references it from later calls. The local record stays intact.

Encrypted reasoning strings also used up the character estimate long before the
model window was full. Valid reported reasoning token counts now replace that
estimate for those items. Missing or invalid counts retain the conservative
estimate. The accounting stays local. The recorder's independent UTF-8 size check
still covers the entire request, including tools.

In a comparison on the first 507 requests, evicting one eighth of the window
projected 91.96% reuse. One quarter gave 92.99%, one third 93.11% and one half
93.25%. A quarter keeps more recent context available than the two larger steps.
The default 120,000-token window now advances in 30,000-token steps. Explicit
settings still win. Compaction preserves complete original messages for the
active batch, even when a result is longer than the voluntary discard target.

## How the replay was checked

1. Reconstruct each history from the opening prompt, assistant calls, results and
   subsequent messages. At the repeated call in slot 02, replace the matching tail
   at its call ID. The original code at `afa03b4` reproduced all 550 sent message
   lists. No model calls were made for the replay.
2. Look back up to 20 requests for the most recent same-agent request with the
   same settings and tools whose complete message list is a prefix of this one.
   In this sample the cached count matched the previous input count less three
   tokens when that input was at least 1,024 tokens. Otherwise it was zero.
   This empirical rule matched all 550 recorded counts. It is specific to the run.
3. Apply the same rule to the revised send views, keeping the recorded replies,
   settings and tool changes fixed. Estimate each changed input count from the
   measured count plus 0.85 times the change in estimated tokens, allowing for the
   reused prefix. Scaling that change by 0.70 to 1.15 gave 93.01–93.10% cached
   and 1.35–1.57 million uncached tokens. This is a sensitivity check. Different
   model behaviour and cache availability could move the result outside that range.
4. Reserve the next 43 requests after choosing the step on 507. For this small
   follow-up sample the recorded share was 84.95% and the replay projected 93.65%.

## Remaining cost and verification

Projected zero-hit requests fell from 71 to 34. Of the remaining 34, 22 accompanied
tool definition changes, ten were starts or warmups and two followed window
eviction. Most tool changes were additions. Freezing tools would change the
self-modification experiment. Even the 516 projected hits required about 337,000
fresh input tokens in total, already above the roughly 205,000 uncached tokens that
a 99% share would allow at the projected input volume.

Compact serialized request bodies increased from 139.6 to 192.2 MB. These are
request bytes before transcript compression. Actual disk usage depends on rotation,
compression and agent behaviour. On the next fresh run, use **Fleet overview** and
each agent's **Telemetry → Prompt cache** to compare total cached input divided by
total measured input, uncached tokens per request, missing measurements and storage.
Use comparable request counts and check how often the agents changed their tools.
