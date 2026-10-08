# Independent adapter review

The architecture reviewer exercised the actual installed Codex CLI using the
production command, resource wrapper and collector against a loopback fake
Responses provider. All six cases passed: each of the three supported model
identifiers returned both text and Aurora function-call data. Every request had
an empty native tool list and the required output schema. Usage mapping and
process cleanup passed. The evidence records the reviewed production hashes.

Review findings were resolved: reserved-provider overrides and an unsupported
strict-config alias were removed; nonfatal startup notices are handled without
accepting native tool activity; CLI stream declarations work without an API key;
transport cleanup and timeout bounds were corrected. Unsupported reasoning
declarations are now refused when the stream is declared. Uncertain subprocess
outcomes hold subsequent invocations for operator inspection.

Final configuration review also approved the seed fixes. Prime configuration takes
precedence over ordinary dotenv files; the selected model subset drives its seed;
CLI seeds omit unsupported token caps. Empty or missing allow-lists remain empty
in both seed and Compose overlay, with regressions for both cases. The production
worker hashes remain identical to the successful six-case evidence.

The fd endpoint, networkless agent, chassis execution and shared-work behavior
remain intact. This is an interface adapter: message history and tool schemas
become prompt data, with validated function-call data returned to the chassis.
Streaming is buffered after validation. The pinned CLI does not establish a hard
output-token ceiling, and unsupported sampling or token-cap controls are refused.

No authentication or external inference was used for this review. Separate-account
model access, refresh behavior and sustainable live concurrency remain untested.
