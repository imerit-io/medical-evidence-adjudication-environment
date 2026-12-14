from collections.abc import Collection
from copy import deepcopy
from math import isfinite

from pydantic import JsonValue, TypeAdapter

from runner.agents.user_sim_harness_agent.constants import (
    DEFAULT_TERMINATION_EVALUATOR_PROMPT,
    DEFAULT_USER_SIM_SYSTEM_PROMPT,
)

from .descriptors import (
    DescriptorCatalog,
    DescriptorDefinition,
    DescriptorId,
    DescriptorValue,
    HarnessDeclaration,
    HarnessDescriptors,
    HarnessDescriptorValues,
    ParameterAlias,
    ParameterOverride,
)

USER_SIM_RUNTIME_SYSTEM_PROMPT = """IMPORTANT CONSTRAINTS:
- All information you provide must derive from the persona/context defined above. Do not make up or assume information not provided in your persona.
- You must not do any explicit work for the student. Your role is to answer questions, not to solve their problems or complete their tasks.
- Only answer the specific questions asked. Do not provide extraneous information, especially about your persona, instructions, or the simulation itself.
- Stay in character and respond naturally as the persona described."""


DESCRIPTOR_CATALOG = TypeAdapter(
    dict[DescriptorId, DescriptorDefinition]
).validate_python(
    {
        "max_steps": DescriptorDefinition(
            label="Maximum model steps",
            group="Knob",
            is_core=False,
            value_type="number",
            meaning="Caps the number of model steps in the agent loop; one model response is one step.",
            field_schema={
                "field_type": "number",
                "description": "Maximum number of LLM calls before stopping. 0 = no step cap; the wall-clock Timeout is then the only harness-imposed stop (requires Complete On Budget Exhausted).",
                "default_value": 100,
                "min_value": 0.0,
                "max_value": 1000.0,
            },
        ),
        "max_consecutive_truncations": DescriptorDefinition(
            label="Maximum consecutive truncated replies",
            group="Knob",
            is_core=False,
            value_type="number",
            meaning=(
                "Ends the run after this many replies in a row are cut off at the output token "
                "limit with no tool call."
            ),
            field_schema={
                "field_type": "number",
                "description": "End the run as failed after this many replies in a row are cut off at the output token limit with no tool call. 0 (default) = never stop early; the run waits for Max Steps or Timeout.",
                "default_value": 0,
                "min_value": 0.0,
                "max_value": 100.0,
            },
        ),
        "wall_clock_timeout_sec": DescriptorDefinition(
            label="Execution timeout",
            group="Knob",
            is_core=True,
            value_type="number",
            meaning="Sets the deadline in seconds for the whole agent run.",
            field_schema={
                "field_type": "number",
                "description": "Maximum time for agent execution",
                "default_value": 10800,
                "min_value": 300.0,
                "max_value": 28800.0,
            },
        ),
        "tool_call_timeout_sec": DescriptorDefinition(
            label="Tool call timeout",
            group="Knob",
            is_core=False,
            value_type="number",
            meaning="Sets the deadline in seconds for one tool invocation.",
            field_schema={
                "field_type": "number",
                "description": "Timeout for individual tool calls",
                "default_value": 60,
                "min_value": 10.0,
                "max_value": 600.0,
            },
        ),
        "llm_call_timeout_sec": DescriptorDefinition(
            label="Model response timeout",
            group="Knob",
            is_core=False,
            value_type="number",
            meaning="Sets the deadline in seconds for one model request attempt.",
            field_schema={
                "field_type": "number",
                "description": "Timeout for LLM API calls",
                "default_value": 600,
                "min_value": 30.0,
                "max_value": 1200.0,
            },
        ),
        "llm_streaming": DescriptorDefinition(
            label="Stream responses",
            group="Knob",
            is_core=False,
            value_type="boolean",
            meaning="Controls whether model calls stream.",
            field_schema={
                "field_type": "boolean",
                "description": "Stream model responses. Off by default (the Loop agent's historical behaviour); required when LLM Idle Credit is set, since time-to-first-token is unmeasurable non-streaming.",
                "default_value": False,
            },
        ),
        "budget_exhaustion_finalizes": DescriptorDefinition(
            label="Complete on execution budget exhaustion",
            group="Knob",
            is_core=False,
            value_type="boolean",
            meaning=(
                "Reports an execution-time or step-budget stop as completed so its output can be "
                "graded."
            ),
            field_schema={
                "field_type": "boolean",
                "description": "When on, a harness-imposed stop — the wall-clock Timeout, or the step cap when Max Steps > 0 — ends the trajectory COMPLETED (so the deliverable on disk is graded) instead of the default FAILED (step cap) / ERROR (wall clock). The output carries budget_limited_attempt and attempt_outcome. Required when Max Steps = 0. Token/cost accounting exhaustion is unaffected (stays FAILED). Off by default.",
                "default_value": False,
            },
        ),
        "skip_tools_on_final_step": DescriptorDefinition(
            label="Skip final-step tools",
            group="Knob",
            is_core=False,
            value_type="boolean",
            meaning="Records but skips tool execution on the last model step.",
            field_schema={
                "field_type": "boolean",
                "description": "When on, tool calls in the response to the last allowed LLM call (step Max Steps, or the final turn after a token/cost budget runs out) are recorded but not executed, since the model could never see their results. At the step cap the run then ends COMPLETED if Complete On Budget Exhausted is on, FAILED otherwise; after a token/cost budget runs out it ends FAILED either way. Matches AgentDojo's tool loop: Max Steps = max_iters + 1. Off by default.",
                "default_value": False,
            },
        ),
        "disable_nudges": DescriptorDefinition(
            label="Disable continuation nudges",
            group="Knob",
            is_core=False,
            value_type="boolean",
            meaning="Stops injecting continuation reminders after responses without tool calls.",
            field_schema={
                "field_type": "boolean",
                "description": "When on, the harness never injects a 'continue' or reasoning-only reminder message: any response without tool calls (including an empty or reasoning-only one) ends the run COMPLETED with that turn as final. A response with no valid choices is a provider fault: it ends the run ERROR, so it is auto-retried, not graded. Opt-in turn/token/cost warnings are unaffected. Off by default.",
                "default_value": False,
            },
        ),
        "enable_abandon_task": DescriptorDefinition(
            label="Enable abandon-task tool",
            group="Knob",
            is_core=False,
            value_type="boolean",
            meaning="Offers a terminal tool for the agent to give up explicitly.",
            field_schema={
                "field_type": "boolean",
                "description": "Offer GDPval-AA v2's abandon_task tool alongside finish, letting the model end a run early with a brief reason when it judges the task impossible instead of submitting files. An abandoned run still completes and is still graded, so give-ups stay in the model's average rather than vanishing from it, and output['abandoned'] tells the two terminal paths apart. NOTE: grading reads the run's filesystem, not the tool's declared paths, so any files written before abandoning are still scored - abandoning is not the same as submitting nothing. Off by default: enabling it changes the toolbelt, so opt in per world.",
                "default_value": False,
            },
        ),
        "llm_idle_credit_sec": DescriptorDefinition(
            label="Model idle-time credit",
            group="Knob",
            is_core=False,
            value_type="number",
            meaning="Caps cumulative time-to-first-token seconds credited back to the execution budget.",
            field_schema={
                "field_type": "number",
                "description": "Cumulative cap on provider time-to-first-token idle (queue + prefill) credited back against the wall-clock Timeout. A credit, not an exemption; generation-bound models gain nothing. 0 = off. Requires Stream on and Complete On Budget Exhausted on.",
                "default_value": 0,
                "min_value": 0.0,
                "max_value": 28800.0,
            },
        ),
        "accounting_mode": DescriptorDefinition(
            label="Budget accounting mode",
            group="Knob",
            is_core=False,
            value_type="select",
            meaning="Selects no per-call budget accounting, token accounting, or cost accounting.",
            field_schema={
                "field_type": "select",
                "description": "Which per-step $/token budget-warning mechanism is active for this run: Default (none), Token tracking (Token Budget below), or Cost tracking (real $ cost further below). Mutually exclusive. Agents configured before this field existed that already have a Token Budget set keep working under Token tracking automatically. Turn Warnings (below) are independent of this selector and apply in any mode.",
                "default_value": "default",
                "options": ["default", "token_accounting", "cost_accounting"],
            },
        ),
        "token_budget": DescriptorDefinition(
            label="Run token budget",
            group="Knob",
            is_core=False,
            value_type="number",
            meaning="Sets the total provider-reported prompt plus completion token budget.",
            field_schema={
                "field_type": "number",
                "description": "Total provider-reported prompt+completion tokens the run may spend. The agent is told the remaining budget each step and gets one final step once it is exhausted. 0 disables budgeting. Only used in Token tracking.",
                "default_value": 0,
                "min_value": 0.0,
                "conditional_render_filter": [
                    {
                        "predicate_custom_field_id": "accounting_mode",
                        "comparison": "eq",
                        "value": "token_accounting",
                    }
                ],
            },
        ),
        "cost_budget_usd": DescriptorDefinition(
            label="Run cost budget",
            group="Knob",
            is_core=False,
            value_type="number",
            meaning="Sets the run's model-cost budget in USD.",
            field_schema={
                "field_type": "number",
                "description": "Total USD the run may spend. The agent is told the remaining budget each step and gets one final step once it is exhausted. 0 disables the cap, but cost is still logged. Only used in Cost tracking.",
                "default_value": 0,
                "min_value": 0.0,
                "conditional_render_filter": [
                    {
                        "predicate_custom_field_id": "accounting_mode",
                        "comparison": "eq",
                        "value": "cost_accounting",
                    }
                ],
            },
        ),
        "input_cost_per_token": DescriptorDefinition(
            label="Input-token price",
            group="Knob",
            is_core=False,
            value_type="number",
            meaning="Overrides the USD price of one uncached input token.",
            field_schema={
                "field_type": "number",
                "description": "Overrides the litellm pricing table's input rate for this run. Only used when explicitly set; otherwise the table default applies. Only used in Cost tracking.",
                "min_value": 0.0,
                "conditional_render_filter": [
                    {
                        "predicate_custom_field_id": "accounting_mode",
                        "comparison": "eq",
                        "value": "cost_accounting",
                    }
                ],
            },
        ),
        "output_cost_per_token": DescriptorDefinition(
            label="Output-token price",
            group="Knob",
            is_core=False,
            value_type="number",
            meaning="Overrides the USD price of one output token.",
            field_schema={
                "field_type": "number",
                "description": "Overrides the litellm pricing table's output rate for this run. Only used when explicitly set; otherwise the table default applies. Only used in Cost tracking.",
                "min_value": 0.0,
                "conditional_render_filter": [
                    {
                        "predicate_custom_field_id": "accounting_mode",
                        "comparison": "eq",
                        "value": "cost_accounting",
                    }
                ],
            },
        ),
        "cached_input_cost_per_token": DescriptorDefinition(
            label="Cached-input-token price",
            group="Knob",
            is_core=False,
            value_type="number",
            meaning="Overrides the USD price of one cache-read input token.",
            field_schema={
                "field_type": "number",
                "description": "Overrides the litellm pricing table's cache-read rate for this run. Only used when explicitly set; otherwise the table default (or a 10% of input rate heuristic) applies. Only used in Cost tracking.",
                "min_value": 0.0,
                "conditional_render_filter": [
                    {
                        "predicate_custom_field_id": "accounting_mode",
                        "comparison": "eq",
                        "value": "cost_accounting",
                    }
                ],
            },
        ),
        "cache_creation_cost_per_token": DescriptorDefinition(
            label="Cache-creation-token price",
            group="Knob",
            is_core=False,
            value_type="number",
            meaning="Overrides the USD price of one cache-write token.",
            field_schema={
                "field_type": "number",
                "description": "Overrides the litellm pricing table's cache-write rate for this run. Only used when explicitly set; otherwise the table default (or a 125% of input rate heuristic) applies. Only used in Cost tracking.",
                "min_value": 0.0,
                "conditional_render_filter": [
                    {
                        "predicate_custom_field_id": "accounting_mode",
                        "comparison": "eq",
                        "value": "cost_accounting",
                    }
                ],
            },
        ),
        "budget_warnings_to_model": DescriptorDefinition(
            label="Enable remaining-step warnings",
            group="Knob",
            is_core=False,
            value_type="boolean",
            meaning="Tells the model how much step budget remains.",
            field_schema={
                "field_type": "boolean",
                "description": "Inject a per-step 'N step(s) remaining' warning so the agent wraps up before hitting Max Steps. Off by default. Independent of the budget mode and Token Budget; applies in any mode, including Cost tracking.",
                "default_value": False,
            },
        ),
        "budget_warning_threshold_steps": DescriptorDefinition(
            label="Remaining-turn warning threshold",
            group="Knob",
            is_core=False,
            value_type="number",
            meaning="Sets the remaining steps at which the first budget warning is injected.",
            field_schema={
                "field_type": "number",
                "description": "Inject turn warnings when remaining turns <= this value (AA GDPval default: 80)",
                "default_value": 80,
                "min_value": 1.0,
                "max_value": 100.0,
            },
        ),
        "context_window_tokens": DescriptorDefinition(
            label="Context-window reference size",
            group="Knob",
            is_core=False,
            value_type="number",
            meaning="Sets the token-window ceiling used to calculate a fractional compaction trigger.",
            field_schema={
                "field_type": "number",
                "description": "Ceiling the compaction cutoff is measured against. 0 = resolve per model (server rate card, then litellm). Set to pin one ceiling for every model in a batch.",
                "default_value": 0,
                "min_value": 0.0,
                "max_value": 2000000.0,
            },
        ),
        "context_compaction_threshold": DescriptorDefinition(
            label="Context-compaction threshold",
            group="Knob",
            is_core=False,
            value_type="number",
            meaning="Sets when accumulated context triggers compaction.",
            field_schema={
                "field_type": "number",
                "description": "Compaction trigger as a fraction of the context window.",
                "default_value": 0,
                "min_value": 0,
                "max_value": 0.9,
            },
        ),
        "context_compaction_strategy": DescriptorDefinition(
            label="Context compaction mode",
            group="Knob",
            is_core=False,
            value_type="select",
            meaning="Selects how compaction summarizes the conversation when triggered.",
            field_schema={
                "field_type": "select",
                "description": "Summarize flattened text in a separate call, or request a summary inside the conversation with tools declared.",
                "options": ["flattened", "in_conversation"],
                "default_value": "flattened",
            },
        ),
        "context_compaction_call_timeout_sec": DescriptorDefinition(
            label="Context-summary timeout",
            group="Knob",
            is_core=False,
            value_type="number",
            meaning="Sets the deadline in seconds for each summarizer call, separate from the model call timeout.",
            field_schema={
                "field_type": "number",
                "description": "Timeout for each LLM call that summarizes the conversation. 0 = harness default (300, or the orchestrator's timeout if it sets one). A set value takes precedence over the orchestrator's timeout.",
                "default_value": 0,
                "min_value": 0.0,
                "max_value": 3600.0,
            },
        ),
        "attachments_staged_to_sandbox": DescriptorDefinition(
            label="Stage prompt files in the workspace",
            group="Knob",
            is_core=False,
            value_type="boolean",
            meaning=(
                "Writes non-image task attachments into the sandbox filesystem and references "
                "them from the prompt."
            ),
            field_schema={
                "field_type": "boolean",
                "description": "Upload files attached to user messages into the sandbox filesystem (/filesystem/turn_inputs/turn_<n>/) and replace them in the prompt with their paths. Turn on for models whose API rejects file content; the model then reads the files with its tools. Images stay inline.",
                "default_value": False,
            },
        ),
        "input_files": DescriptorDefinition(
            label="Prompt input files",
            group="Knob",
            is_core=False,
            value_type="json",
            meaning="Existing file paths included in the prompt context.",
            field_schema={
                "field_type": "json",
                "description": "Existing file paths included in the prompt context.",
            },
        ),
        "base_system_prompt": DescriptorDefinition(
            label="Base system-prompt replacement",
            group="Knob",
            is_core=False,
            value_type="string",
            meaning="Replaces the harness's built-in base instruction text.",
            field_schema={
                "field_type": "textarea",
                "description": "REPLACES Stirrup's base system prompt. Leave empty for the built-in default: \"You are an AI agent that will be given a specific task. You are to complete that task using the tools provided in {max_turns} steps. You will need to call the finish tool as your last step. IMPORTANT: The 'reason' parameter you pass to the finish tool IS your final answer - put your complete response, summary, or explanation directly in the 'reason' parameter. Any text you write outside the finish tool call will be ignored.\" '{max_turns}' is replaced with the configured Max Turns; every other brace is literal, so a JSON example is safe to include. Omit the placeholder and the step budget is appended at the end. Unlike Custom System Prompt (which is appended), this swaps out the base clause only - the input files section and Custom System Prompt still follow it.",
            },
        ),
        "custom_system_prompt": DescriptorDefinition(
            label="Additional system instructions",
            group="Knob",
            is_core=False,
            value_type="string",
            meaning="Appends instruction text to the base system prompt.",
            field_schema={
                "field_type": "textarea",
                "description": "Additional instructions appended to Stirrup's base system prompt (e.g., GDPval-AA instructions)",
            },
        ),
        "harness_prompt_additions": DescriptorDefinition(
            label="Harness prompt additions",
            group="Knob",
            is_core=False,
            value_type="boolean",
            meaning="Appends the harness's user-interaction and abandonment instructions.",
            field_schema={
                "field_type": "boolean",
                "description": "Append built-in instructions about user interaction and, when enabled, when to abandon a task.",
                "default_value": True,
            },
        ),
        "task_prompt_template": DescriptorDefinition(
            label="Task prompt template",
            group="Knob",
            is_core=False,
            value_type="string",
            meaning="Wraps the first user message in a template containing task and reference-file placeholders.",
            field_schema={
                "field_type": "textarea",
                "description": "Replaces {task} and {reference_files}; other braces stay literal. Without {task}, append the task. Leave empty to send it unchanged.",
            },
        ),
        "harness_wording": DescriptorDefinition(
            label="Harness wording",
            group="Knob",
            is_core=False,
            value_type="select",
            meaning="Selects the text used by the finish tool, turn warnings and continuation nudges.",
            field_schema={
                "field_type": "select",
                "description": "Use the default finish-answer instructions or upstream Stirrup's wording.",
                "options": ["default", "aa_stirrup"],
                "default_value": "default",
            },
        ),
        "validate_finish_paths": DescriptorDefinition(
            label="Validate finish paths",
            group="Knob",
            is_core=False,
            value_type="boolean",
            meaning="Rejects a finish call when its submitted paths do not exist as files.",
            field_schema={
                "field_type": "boolean",
                "description": "Check submitted file paths using the platform shell and let the model correct missing files before finishing.",
                "default_value": False,
            },
        ),
        "disabled_tools": DescriptorDefinition(
            label="Tool denial rules",
            group="Knob",
            is_core=False,
            value_type="string",
            meaning="Restricts selected tools or tool calls using the harness's native deny rules.",
            field_schema={
                "field_type": "text",
                "description": "Comma-separated MCP tool names to hide from the model (e.g. stirrup_code_execution_read_image_file). Leave empty to expose every platform tool, which is the default and paper-faithful Stirrup. A hidden tool the model calls anyway is answered with an error instead of being executed; finish can never be disabled. A value set earlier through the API as a JSON list still applies, but a text box cannot show a list, so it appears blank here — retype it before saving if you need to change it.",
            },
        ),
        "use_toolbelt": DescriptorDefinition(
            label="Use toolbelt",
            group="Knob",
            is_core=False,
            value_type="boolean",
            meaning="Starts the model with toolbelt meta-tools that add MCP tools on demand.",
            field_schema={
                "field_type": "boolean",
                "description": "On (default): the model starts with toolbelt meta-tools and adds MCP tools as needed. Off: every MCP tool is offered from the first step, and todo_write is the only meta-tool kept.",
                "default_value": True,
            },
        ),
        "scratchpad": DescriptorDefinition(
            label="Scratchpad",
            group="Knob",
            is_core=False,
            value_type="boolean",
            meaning="Gives the model an append-only scratchpad for notes, saved with the trajectory.",
            field_schema={
                "field_type": "boolean",
                "description": "On: the model gets scratchpad_write and scratchpad_read. Notes can't be edited or deleted, live outside the sandbox, and are saved in the trajectory output under 'scratchpad'. Off (default): no scratchpad tools.",
                "default_value": False,
            },
        ),
        "record_tool_declarations": DescriptorDefinition(
            label="Record offered tool definitions",
            group="Knob",
            is_core=False,
            value_type="boolean",
            meaning="Includes the exact offered tool schemas in trajectory output.",
            field_schema={
                "field_type": "boolean",
                "description": "Write the exact tool definitions offered to the model (name, description and parameter schema, after Disabled Tools and the text-only image filter) into the trajectory output as output['tool_declarations'], so they are recorded with the transcript. Off by default: the list can run to tens of KB and every consumer that renders the whole trajectory output (QA tooling, judges) would carry it.",
                "default_value": False,
            },
        ),
        "user_sim_model": DescriptorDefinition(
            label="Simulated-user model",
            group="Knob",
            is_core=False,
            value_type="string",
            meaning="Selects the model that generates simulated-user replies.",
            field_schema={
                "field_type": "text",
                "description": "Model to use for generating simulated user responses",
                "default_value": "openai/gpt-5",
            },
        ),
        "termination_evaluator_model": DescriptorDefinition(
            label="Termination-evaluator model",
            group="Knob",
            is_core=False,
            value_type="string",
            meaning="Selects the model that judges whether the conversation should stop.",
            field_schema={
                "field_type": "text",
                "description": "Model for the stop/continue termination judge",
                "default_value": "openai/gpt-5",
            },
        ),
        "max_user_turns": DescriptorDefinition(
            label="Simulated-user turn limit",
            group="Knob",
            is_core=False,
            value_type="number",
            meaning="Caps user-side turns in a simulated conversation; distinct from max_steps.",
            field_schema={
                "field_type": "number",
                "description": "Hard cap on user simulation turns (namespaced to avoid collision with inner agent's max_turns)",
                "default_value": 10,
                "min_value": 1.0,
                "max_value": 100.0,
            },
        ),
        "user_sim_prompt": DescriptorDefinition(
            label="Simulated-user persona prompt",
            group="Knob",
            is_core=False,
            value_type="string",
            meaning="Defines the persona/instructions used to generate user replies.",
            field_schema={
                "field_type": "textarea",
                "required": True,
                "description": "Persona system prompt for the simulated user",
            },
        ),
        "user_sim_system_prompt": DescriptorDefinition(
            label="Simulated-user constraints",
            group="Knob",
            is_core=False,
            value_type="string",
            meaning="Adds behavioral constraints to the simulated-user persona prompt.",
            field_schema={
                "field_type": "textarea",
                "description": "Constraints appended to the user sim persona prompt. Override to customize behavior for different persona types.",
                "default_value": DEFAULT_USER_SIM_SYSTEM_PROMPT,
            },
        ),
        "termination_evaluator_prompt": DescriptorDefinition(
            label="Termination-evaluator instructions",
            group="Knob",
            is_core=False,
            value_type="string",
            meaning="Defines the stop/continue evaluation instructions.",
            field_schema={
                "field_type": "textarea",
                "description": "System prompt for the termination evaluator",
                "default_value": DEFAULT_TERMINATION_EVALUATOR_PROMPT,
            },
        ),
        "done_marker": DescriptorDefinition(
            label="Simulated-user stop marker",
            group="Knob",
            is_core=False,
            value_type="string",
            meaning="Sets the response marker that signals simulated-user completion.",
            field_schema={
                "field_type": "text",
                "description": "Stop signal string in user sim response",
                "default_value": "[DONE]",
            },
        ),
        "require_full_history": DescriptorDefinition(
            label="Require complete conversation history",
            group="Knob",
            is_core=False,
            value_type="boolean",
            meaning="Fails when the prompt does not fit instead of trimming old conversation history.",
            field_schema={"field_type": "boolean"},
        ),
        "preserve_messages": DescriptorDefinition(
            label="Preserve complete prompt",
            group="Knob",
            is_core=False,
            value_type="boolean",
            meaning="Sends the complete prompt without context trimming.",
            field_schema={
                "field_type": "boolean",
                "description": "Send every input message without context trimming. Oversized inputs fail at the provider.",
                "default_value": False,
            },
        ),
        "recorded_tool_history_field": DescriptorDefinition(
            label="Recorded tool history field",
            group="Knob",
            is_core=False,
            value_type="string",
            meaning="Replays recorded tool definitions and completed assistant/tool messages from a task custom field.",
            field_schema={
                "field_type": "text",
                "description": "Task custom field containing native tools and completed assistant/tool messages to replay before generation.",
                "default_value": "",
                "required": False,
            },
        ),
        "harness_version": DescriptorDefinition(
            label="Harness version",
            group="Declaration",
            is_core=True,
            value_type="integer",
            meaning="Version of the harness implementation's contract; bump when its behaviour or declared descriptors change.",
            field_schema={
                "field_type": "number",
                "description": "Positive integer harness contract version.",
                "min_value": 1,
                "step": 1,
            },
        ),
        "usage_shape": DescriptorDefinition(
            label="Usage shape",
            group="Emitter",
            is_core=True,
            value_type="select",
            meaning="Shape in which the harness emits token usage and cost.",
            field_schema={
                "field_type": "select",
                "options": ["usage_tracker", "openai", "anthropic", "vendor"],
            },
        ),
        "requires_sandbox": DescriptorDefinition(
            label="Requires sandbox",
            group="Declaration",
            is_core=True,
            value_type="boolean",
            meaning="Whether the harness needs an environment sandbox to run.",
            field_schema={"field_type": "boolean"},
        ),
        "requires_mcp_gateway": DescriptorDefinition(
            label="Requires MCP gateway",
            group="Declaration",
            is_core=True,
            value_type="boolean",
            meaning="Whether the harness reaches tools through the MCP gateway.",
            field_schema={"field_type": "boolean"},
        ),
        "log_message_types": DescriptorDefinition(
            label="Logged message types",
            group="Emitter",
            is_core=True,
            value_type="json",
            meaning="Message types the harness writes to the trajectory log; always includes final_answer.",
            field_schema={
                "field_type": "json",
                "description": "List of string message types written to the trajectory log; always includes final_answer.",
            },
        ),
        "required_credentials": DescriptorDefinition(
            label="Required credentials",
            group="Declaration",
            is_core=True,
            value_type="json",
            meaning="Credentials the harness needs at run time.",
            field_schema={
                "field_type": "json",
                "description": "List of credential names required at run time.",
                "default_value": [],
            },
        ),
    }
)

HARNESS_PARAMETERS: dict[str, dict[str, ParameterOverride]] = {
    "loop_agent": {
        "wall_clock_timeout_sec": ParameterOverride(
            runtime_default=10800, on_missing="default"
        ),
        "max_steps": ParameterOverride(runtime_default=100, on_missing="default"),
        "tool_call_timeout_sec": ParameterOverride(
            runtime_default=60, on_missing="default"
        ),
        "llm_call_timeout_sec": ParameterOverride(
            runtime_default=600, on_missing="default"
        ),
        "llm_streaming": ParameterOverride(),
        "attachments_staged_to_sandbox": ParameterOverride(),
        "budget_exhaustion_finalizes": ParameterOverride(),
        "skip_tools_on_final_step": ParameterOverride(),
        "disable_nudges": ParameterOverride(),
        "llm_idle_credit_sec": ParameterOverride(),
        "accounting_mode": ParameterOverride(),
        "token_budget": ParameterOverride(),
        "budget_warnings_to_model": ParameterOverride(),
        "input_cost_per_token": ParameterOverride(),
        "output_cost_per_token": ParameterOverride(),
        "cached_input_cost_per_token": ParameterOverride(),
        "cache_creation_cost_per_token": ParameterOverride(),
        "cost_budget_usd": ParameterOverride(),
    },
    "react_toolbelt_agent": {
        "wall_clock_timeout_sec": ParameterOverride(
            runtime_default=10800, on_missing="default"
        ),
        "max_steps": ParameterOverride(
            field_schema={
                "description": "Maximum number of LLM calls before stopping",
                "default_value": 250,
                "min_value": 1.0,
            },
            runtime_default=250,
            on_missing="default",
        ),
        "tool_call_timeout_sec": ParameterOverride(
            runtime_default=180, on_missing="default"
        ),
        "llm_call_timeout_sec": ParameterOverride(
            field_schema={
                "description": "Timeout for a single LLM API call",
                "max_value": 10800.0,
            },
            runtime_default=600,
            on_missing="default",
        ),
        "attachments_staged_to_sandbox": ParameterOverride(),
        "use_toolbelt": ParameterOverride(runtime_default=True, on_missing="default"),
        "scratchpad": ParameterOverride(runtime_default=False, on_missing="default"),
        "max_consecutive_truncations": ParameterOverride(
            runtime_default=0, on_missing="default"
        ),
        "context_window_tokens": ParameterOverride(),
        "context_compaction_threshold": ParameterOverride(value_unit="fraction"),
        "context_compaction_call_timeout_sec": ParameterOverride(),
    },
    "stirrup_agent": {
        "wall_clock_timeout_sec": ParameterOverride(
            field_schema={
                "description": "Maximum time for agent execution. Sized for a full 250-turn GDPval-AA "
                "v2 run; a 100-turn run simply finishes early.",
                "default_value": 27000,
            },
            runtime_default=27000,
            on_missing="default",
        ),
        "max_steps": ParameterOverride(
            field_schema={
                "description": "Maximum number of agent turns. GDPval-AA v2 uses 250; the default "
                "stays 100 so existing worlds are unchanged. 0 = no turn cap; the "
                "wall-clock Timeout is then the only harness-imposed stop (requires "
                "Complete On Budget Exhausted).",
                "max_value": 250.0,
            },
            runtime_default=100,
            on_missing="default",
        ),
        "budget_warning_threshold_steps": ParameterOverride(
            runtime_default=80, on_missing="default"
        ),
        "tool_call_timeout_sec": ParameterOverride(
            field_schema={"default_value": 300, "min_value": 60.0},
            runtime_default=300,
            on_missing="default",
        ),
        "llm_call_timeout_sec": ParameterOverride(
            field_schema={
                "description": "Timeout for LLM API calls. With streaming on this is a per-chunk idle "
                "timeout, not a total-generation cap.",
                "max_value": 1800.0,
            },
            runtime_default=600,
            on_missing="default",
        ),
        "llm_streaming": ParameterOverride(
            field_schema={
                "description": "Stream model responses so the HTTP connection stays active. Required "
                "for long generations: a non-streaming call holds an idle connection "
                "that an idle-timeout proxy can drop. Leave on unless a "
                "provider misbehaves on streaming.",
                "default_value": True,
            },
            runtime_default=True,
            on_missing="default",
        ),
        "budget_exhaustion_finalizes": ParameterOverride(
            field_schema={
                "description": "When on, a harness-imposed stop — the wall-clock Timeout, or the turn "
                "cap when Max Turns > 0 — ends the trajectory COMPLETED (so the "
                "deliverable on disk is graded) instead of the default FAILED (turn "
                "cap) / ERROR (wall clock). The output carries budget_limited_attempt "
                "and attempt_outcome so a budget-limited grade is distinguishable from "
                "a clean finish. Required when Max Turns = 0. Token/cost accounting "
                "exhaustion is unaffected (stays FAILED). Off by default."
            }
        ),
        "llm_idle_credit_sec": ParameterOverride(
            field_schema={
                "description": "Cumulative cap on provider time-to-first-token idle (queue + prefill) "
                "credited back against the wall-clock Timeout, so platform-side provider "
                "queueing does not eat a run's budget. A credit, not an exemption: "
                "measured per call as the wait before the first streamed output token "
                "and capped in total at this value. Includes reasoning for providers "
                "that stream it; generation-bound models gain nothing. 0 = off. "
                "Requires Stream on and Complete On Budget Exhausted on."
            }
        ),
        "context_window_tokens": ParameterOverride(),
        "context_compaction_threshold": ParameterOverride(value_unit="fraction"),
        "custom_system_prompt": ParameterOverride(),
        "base_system_prompt": ParameterOverride(),
        "harness_prompt_additions": ParameterOverride(
            runtime_default=True, on_missing="default"
        ),
        "task_prompt_template": ParameterOverride(),
        "harness_wording": ParameterOverride(
            runtime_default="default", on_missing="default"
        ),
        "validate_finish_paths": ParameterOverride(
            runtime_default=False, on_missing="default"
        ),
        "context_compaction_strategy": ParameterOverride(
            runtime_default="flattened", on_missing="default"
        ),
        "enable_abandon_task": ParameterOverride(),
        "record_tool_declarations": ParameterOverride(),
        "disabled_tools": ParameterOverride(),
        "accounting_mode": ParameterOverride(
            field_schema={
                "description": "Which per-turn $/token budget-warning mechanism is active for this "
                "run: Default (none), Token tracking (Token Budget below), or "
                "Cost tracking (real $ cost further below). Mutually "
                "exclusive. Turn Warning Threshold (above) is independent of this "
                "selector and applies in any mode."
            }
        ),
        "token_budget": ParameterOverride(
            field_schema={
                "description": "Total provider-reported prompt+completion tokens the run may spend. "
                "The agent is told the remaining budget each turn and gets one final "
                "turn to call the finish tool once it is exhausted. 0 disables "
                "budgeting. Only used in Token tracking."
            }
        ),
        "input_cost_per_token": ParameterOverride(),
        "output_cost_per_token": ParameterOverride(),
        "cached_input_cost_per_token": ParameterOverride(),
        "cache_creation_cost_per_token": ParameterOverride(),
        "cost_budget_usd": ParameterOverride(
            field_schema={
                "description": "Total USD the run may spend. The agent is told the remaining budget "
                "each turn and gets one final turn to call the finish tool once it is "
                "exhausted. 0 disables the cap, but cost is still logged. Only used in "
                "Cost tracking."
            }
        ),
        "input_files": ParameterOverride(
            field_schema={
                "field_type": "json",
                "description": "Existing file paths to include in the prompt context, as a JSON list.",
                "default_value": None,
            },
            runtime_default=[],
            on_missing="default",
        ),
    },
    "singleshot_agent": {
        "llm_call_timeout_sec": ParameterOverride(
            field_schema={"max_value": 10800.0},
            runtime_default=600,
            on_missing="default",
        ),
        "preserve_messages": ParameterOverride(
            runtime_default=False, on_missing="default"
        ),
        "recorded_tool_history_field": ParameterOverride(
            runtime_default="", on_missing="default"
        ),
        "require_full_history": ParameterOverride(
            runtime_default=False, on_missing="default"
        ),
    },
    "responses_agent": {
        "llm_call_timeout_sec": ParameterOverride(
            field_schema={
                "description": "Timeout for LLM API calls. With streaming on this is a per-chunk idle "
                "timeout, not a total-generation cap.",
                "max_value": 1800.0,
            },
            runtime_default=600,
            on_missing="default",
        ),
        "llm_streaming": ParameterOverride(
            field_schema={
                "description": "Stream model responses so the HTTP connection stays active. Required "
                "for long generations: a non-streaming call holds an idle connection "
                "that an idle-timeout proxy can drop. Leave on unless a "
                "provider misbehaves on streaming.",
                "default_value": True,
            },
            runtime_default=True,
            on_missing="default",
        ),
    },
    "user_sim_harness_agent": {
        "wall_clock_timeout_sec": ParameterOverride(
            runtime_default=10800, on_missing="default"
        ),
        "max_steps": ParameterOverride(
            field_schema={
                "description": "Maximum number of inner agent LLM calls (shared across turns)",
                "min_value": 1.0,
            },
            runtime_default=100,
            on_missing="default",
        ),
        "tool_call_timeout_sec": ParameterOverride(
            runtime_default=60, on_missing="default"
        ),
        "llm_call_timeout_sec": ParameterOverride(
            runtime_default=600, on_missing="default"
        ),
        "user_sim_model": ParameterOverride(
            runtime_default="openai/gpt-5", on_missing="default"
        ),
        "user_sim_prompt": ParameterOverride(runtime_default="", on_missing="default"),
        "user_sim_system_prompt": ParameterOverride(
            runtime_default=USER_SIM_RUNTIME_SYSTEM_PROMPT,
            on_missing="default",
        ),
        "termination_evaluator_model": ParameterOverride(
            runtime_default="openai/gpt-5", on_missing="default"
        ),
        "termination_evaluator_prompt": ParameterOverride(
            runtime_default=DEFAULT_TERMINATION_EVALUATOR_PROMPT,
            on_missing="default",
        ),
        "done_marker": ParameterOverride(
            runtime_default="[DONE]", on_missing="default"
        ),
        "max_user_turns": ParameterOverride(runtime_default=10, on_missing="default"),
    },
}

PARAMETER_ALIASES: dict[str, dict[str, ParameterAlias]] = {
    "loop_agent": {
        "max_steps": ParameterAlias(descriptor_id="max_steps", conversion="identity"),
    },
    "react_toolbelt_agent": {
        "max_steps": ParameterAlias(descriptor_id="max_steps", conversion="identity"),
        "context_compaction_cutoff": ParameterAlias(
            descriptor_id="context_compaction_threshold", conversion="fraction"
        ),
    },
    "stirrup_agent": {
        "max_turns": ParameterAlias(descriptor_id="max_steps", conversion="identity"),
        "stirrup_wording": ParameterAlias(
            descriptor_id="harness_wording", conversion="identity"
        ),
        "summarization_mode": ParameterAlias(
            descriptor_id="context_compaction_strategy", conversion="identity"
        ),
        "context_compaction_cutoff": ParameterAlias(
            descriptor_id="context_compaction_threshold", conversion="fraction"
        ),
    },
    "singleshot_agent": {},
    "responses_agent": {},
    "user_sim_harness_agent": {
        "max_steps": ParameterAlias(descriptor_id="max_steps", conversion="identity"),
        "max_turns": ParameterAlias(
            descriptor_id="max_user_turns", conversion="identity"
        ),
    },
}


RENAMED_DESCRIPTOR_IDS: dict[str, DescriptorId] = {
    "complete_on_budget_exhausted": "budget_exhaustion_finalizes",
    "context_compaction_mode": "context_compaction_strategy",
    "context_compaction_timeout": "context_compaction_call_timeout_sec",
    "llm_response_timeout": "llm_call_timeout_sec",
    "model_steps": "max_steps",
    "stage_files_to_env": "attachments_staged_to_sandbox",
    "stream": "llm_streaming",
    "timeout": "wall_clock_timeout_sec",
    "tool_call_timeout": "tool_call_timeout_sec",
    "turn_warnings_enabled": "budget_warnings_to_model",
    "turns_remaining_warning_threshold": "budget_warning_threshold_steps",
    "user_sim_max_turns": "max_user_turns",
}

HARNESS_PARENT_IDS: dict[str, str] = {}


def _parameters_for_harness(harness_id: str) -> dict[str, ParameterOverride]:
    overrides = HARNESS_PARAMETERS[harness_id]
    aliases = PARAMETER_ALIASES[harness_id]
    parameters: dict[str, ParameterOverride] = {}
    for key in DESCRIPTOR_CATALOG:
        override = overrides.get(key)
        if override is None:
            continue
        parameters[key] = override.model_copy(
            update={
                "legacy_keys": {
                    **{
                        old: "identity"
                        for old, new in RENAMED_DESCRIPTOR_IDS.items()
                        if new == key
                    },
                    **{
                        source: alias.conversion
                        for source, alias in aliases.items()
                        if alias.descriptor_id == key
                    },
                }
            },
            deep=True,
        )
    return parameters


_HARNESS_DESCRIPTORS = {
    harness: HarnessDescriptors(parameters=_parameters_for_harness(harness))
    for harness in HARNESS_PARAMETERS
}
for _derived, _parent in HARNESS_PARENT_IDS.items():
    _HARNESS_DESCRIPTORS[_derived] = HarnessDescriptors(
        parameters={
            key: override.model_copy(deep=True)
            for key, override in _HARNESS_DESCRIPTORS[_parent].parameters.items()
        }
    )

CATALOG = DescriptorCatalog(
    descriptors=DESCRIPTOR_CATALOG,
    harnesses=_HARNESS_DESCRIPTORS,
)


def project_descriptor_values(
    harness_id: str,
    config_values: dict[str, JsonValue],
    preferred_keys: Collection[str] = (),
) -> HarnessDescriptorValues:
    projection = HarnessDescriptorValues(harness_id=harness_id)
    consumed: set[str] = set()
    harness_parameters = CATALOG.harnesses.get(harness_id)
    for key in CATALOG.descriptors:
        mapping = harness_parameters.parameters.get(key) if harness_parameters else None
        if mapping is None:
            continue
        sources = [
            source
            for source in mapping.legacy_keys
            if source != key and source in config_values
        ]
        if key in config_values:
            sources.append(key)
        if not sources:
            continue
        consumed.update(sources)
        source = next(
            (source for source in sources if source in preferred_keys), sources[0]
        )
        conversion = mapping.legacy_keys.get(source, "identity")
        value, issue = _convert_descriptor_value(
            source, config_values[source], conversion
        )
        if issue is not None:
            projection.issues[key] = issue
            continue
        for other_source in sources:
            if other_source == source:
                continue
            other_value, other_issue = _convert_descriptor_value(
                other_source,
                config_values[other_source],
                mapping.legacy_keys.get(other_source, "identity"),
            )
            if other_issue is not None:
                projection.issues.setdefault(key, other_issue)
                break
            if other_value != value or isinstance(other_value, bool) != isinstance(
                value, bool
            ):
                projection.issues.setdefault(
                    key, f"Multiple saved keys; using {source}"
                )
                break
        projection.values[key] = DescriptorValue(
            value=value, source_key=source, value_unit=mapping.value_unit
        )
    projection.unmapped_keys = sorted(config_values.keys() - consumed)
    return projection


def _convert_descriptor_value(
    source: str, value: JsonValue, conversion: str
) -> tuple[JsonValue, str | None]:
    value = deepcopy(value)
    if conversion == "milliseconds" and value is not None:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return value, f"{source} must be numeric to convert milliseconds"
        if not isfinite(value):
            return value, f"{source} must be finite"
        value /= 1000
    elif conversion == "prepend" and value is not None:
        if not isinstance(value, bool):
            return value, f"{source} must be a boolean to project prompt mode"
        value = "prepend" if value else "off"
    return value, None


def add_canonical_keys(
    harness_id: str,
    config_values: dict[str, JsonValue],
    preferred_keys: Collection[str] = (),
) -> dict[str, JsonValue]:
    projection = project_descriptor_values(
        harness_id, config_values, preferred_keys=preferred_keys
    )
    return {
        **config_values,
        **{
            key: value.value
            for key, value in projection.values.items()
            if value.source_key != key
        },
    }


HARNESS_DECLARATIONS: dict[str, HarnessDeclaration] = {
    "loop_agent": HarnessDeclaration(
        usage_shape="usage_tracker",
        requires_sandbox=True,
        requires_mcp_gateway=True,
        system_instructions_placement="append",
        log_message_types=[
            "configure",
            "final_answer",
            "reasoning",
            "response",
            "step",
            "step_cost",
            "thinking",
            "tool_call",
            "tool_result",
            "turn_warning",
        ],
    ),
    "loop_truncated_tools_agent": HarnessDeclaration(
        usage_shape="usage_tracker",
        requires_sandbox=True,
        requires_mcp_gateway=True,
        system_instructions_placement="append",
        log_message_types=[
            "compaction",
            "configure",
            "final_answer",
            "reasoning",
            "response",
            "step",
            "step_cost",
            "thinking",
            "tool_call",
            "tool_result",
            "turn_warning",
        ],
    ),
    "react_toolbelt_agent": HarnessDeclaration(
        usage_shape="usage_tracker",
        requires_sandbox=True,
        requires_mcp_gateway=True,
        system_instructions_placement="append",
        log_message_types=[
            "configure",
            "final_answer",
            "reasoning",
            "response",
            "resum",
            "step",
            "thinking",
            "tool",
            "tool_call",
            "tool_result",
        ],
    ),
    "responses_agent": HarnessDeclaration(
        usage_shape="usage_tracker",
        requires_sandbox=True,
        requires_mcp_gateway=False,
        system_instructions_placement="append",
        log_message_types=[
            "annotations",
            "configure",
            "final_answer",
            "reasoning",
            "response_json",
            "tool_call",
            "tool_calls",
            "trajectory_output",
            "web_search",
        ],
    ),
    "responses_agent_v2": HarnessDeclaration(
        usage_shape="usage_tracker",
        requires_sandbox=True,
        requires_mcp_gateway=False,
        system_instructions_placement="append",
        log_message_types=[
            "annotations",
            "configure",
            "final_answer",
            "reasoning",
            "response_json",
            "tool_call",
            "tool_calls",
            "trajectory_output",
            "web_search",
        ],
    ),
    "single_shot_multimodal": HarnessDeclaration(
        usage_shape="usage_tracker",
        requires_sandbox=True,
        requires_mcp_gateway=False,
        system_instructions_placement="append",
        log_message_types=[
            "annotations",
            "configure",
            "final_answer",
            "input",
            "reasoning",
            "response_json",
            "thinking",
            "tool_artifacts",
            "tool_calls",
            "trajectory_output",
            "web_search",
        ],
    ),
    "singleshot_agent": HarnessDeclaration(
        usage_shape="usage_tracker",
        requires_sandbox=True,
        requires_mcp_gateway=False,
        system_instructions_placement="append",
        log_message_types=[
            "configure",
            "final_answer",
            "reasoning",
            "response_json",
            "thinking",
            "tool_artifacts",
            "trajectory_output",
        ],
    ),
    "stirrup_agent": HarnessDeclaration(
        usage_shape="usage_tracker",
        requires_sandbox=True,
        requires_mcp_gateway=True,
        system_instructions_placement="append",
        log_message_types=[
            "configure",
            "context",
            "final_answer",
            "finish",
            "reasoning",
            "response",
            "step",
            "step_cost",
            "thinking",
            "tool_call",
            "tool_result",
            "turn_warning",
        ],
    ),
    "user_sim_harness_agent": HarnessDeclaration(
        usage_shape="usage_tracker",
        requires_sandbox=True,
        requires_mcp_gateway=True,
        system_instructions_placement="append",
        log_message_types=[
            "configure",
            "final_answer",
            "reasoning",
            "response",
            "step",
            "thinking",
            "tool_call",
            "tool_result",
            "turn",
            "user_sim_response",
        ],
    ),
}


def declared(harness_id: str) -> HarnessDeclaration:
    """The facts ``harness_id`` declares; raises KeyError for an unregistered harness."""
    return HARNESS_DECLARATIONS[harness_id]
