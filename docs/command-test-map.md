# Command Test Map

Keep this file in sync when bot commands or listener-driven command behavior changes.

Update checklist:

1. Add or update focused tests in the matching `tests/test_<area>.py` (cog tests are split by cog; shared factories live in `tests/tinki_test_support.py`)
2. Run `python3 -m pytest --collect-only -q`
3. Refresh the command-to-test mapping below
4. Run the narrowest relevant pytest slice, then `python3 -m pytest -q` when the change is broad

This map is intentionally strict: it lists tests that directly call command methods or `.callback` paths. Broader helper or listener coverage may exist separately.

Shared smoke coverage: `test_all_registered_commands_have_smoke_cases_and_invoke_cleanly` runs every registered text command through a safe mocked invocation path and fails if a new command is added without a smoke case.

## AI Listeners

Redacted-file banter coverage: `test_on_message_redacted_files_parody_before_ai_generation`, `test_redacted_files_parody_preserves_normal_analysis`, `test_redacted_files_parody_preserves_attachment_and_reply_context`, and `test_on_message_ignores_unaddressed_redacted_files_banter` cover the TINKILEAKS parody and its source/context boundaries.
Tagged cameos and document images: `test_redacted_files_parody_includes_tagged_cameo_and_image`, `test_redacted_files_cameos_limit_sanitize_and_ignore_unmentioned_users`, `test_redacted_files_parody_falls_back_when_attachments_forbidden`, and `test_redacted_files_parody_falls_back_when_render_fails` cover targeted page questions, real PNG output, name sanitization, and text fallbacks.
Personalized document content: `test_redacted_files_personalized_annotations` and `test_redacted_files_image_draws_tagged_names_and_annotations` cover Jun/Cate and Lhea's exact-name parody headings and verify names are actually drawn onto the PNG.
The exact reply assertion and image draw assertions also cover the removal of explicit parody/fiction labels while preserving the gnome-agency jokes and redaction stamp.
`test_redacted_files_sends_separate_documents_for_each_tagged_person` verifies one PNG per tagged person in a single Discord response. Personalized annotation coverage includes Whiptail's requested headings as well as Jun/Cate and Lhea.
`test_redacted_files_personalized_annotations` also verifies the screenshot's Whippy display-name alias selects Whiptail's headings.
The tagged cameo/image listener test includes `release the files on @cate` and generic tagged record leaks; `test_tagged_release_request_preserves_real_document_analysis` verifies sensitive-record, source-link, and negated requests bypass the meme.

| Behavior | Direct tests |
| --- | --- |
| `@Tinki-bot <message>` | `test_on_message_strips_mention_and_truncates_text`, `test_on_message_short_circuits_hard_stop_refusal_before_ai_generation`, `test_on_message_roasts_erotic_request_before_ai_generation`, `test_on_message_roasts_spicy_writing_request_before_ai_generation`, `test_on_message_does_not_roast_spicy_food_message`, `test_on_message_replies_with_meme_steam_key_without_openai`, `test_steam_key_meme_skips_legitimate_purchase_help`, `test_on_message_passes_current_awareness_context_to_grounded_reply`, `test_on_message_passes_link_context_to_grounded_reply_when_addressed`, `test_on_message_sends_addressed_image_to_openai_vision`, `test_on_message_sanitizes_old_creature_labels_from_ai_reply`, `test_generate_grounded_reply_falls_back_to_source_hint_after_stale_current_draft`, `test_generate_grounded_reply_falls_back_to_resident_evil_source_hint`, `test_on_message_answers_drg_calculator_question_before_ai_generation`, `test_on_message_rejects_drg_dragoon_correction_for_calculator_context`, `test_on_message_accepts_drg_dragoon_for_final_fantasy_context`, `test_on_message_rejects_drg_calculator_denial_when_history_has_receipts`, `test_on_message_rejects_drg_final_fantasy_context_switch_when_history_has_calculator_receipts`, `test_on_message_answers_weekday_letter_followup_from_history_before_ai_generation`, `test_on_message_reports_handle_mention_errors`, `test_on_message_reports_openai_unavailable_when_generation_fails`, `test_on_message_reports_openai_out_of_money_for_insufficient_quota` |
| Plain-text `Tinki`/`Tinki-bot` references without ping (ignored) & pinged status checks | `test_on_message_ignores_plain_tinki_reference_without_ping`, `test_on_message_ignores_the_bot_reference_without_tinki_name_or_ping`, `test_on_message_ignores_bot_pronoun_status_without_tinki_name_or_ping`, `test_on_message_answers_dead_bot_status_without_openai_or_old_creature_terms`, `test_on_message_answers_not_working_bot_status_as_broken_status`, `test_on_message_answers_tinki_is_dumb_without_openai_or_old_creature_terms`, `test_on_message_answers_alive_bot_status_when_pinged`, `test_on_message_stays_silent_for_tinki_shut_up`, `test_on_message_ignores_tinki_reference_after_discord_link_preview`, `test_on_message_ignores_unrelated_bot_lane_reference`, `test_on_message_ignores_link_without_tinki_name_or_ping`, `test_on_message_ignores_image_without_tinki_name_or_ping` |
| `@Tinki-bot <Discord message link> [instruction]` | `test_on_message_replies_directly_to_linked_discord_message`, `test_on_message_rejects_linked_discord_message_from_other_guild`, `test_on_message_refuses_hard_stop_instruction_even_with_discord_link` |
| Unmentioned Discord message links | `test_on_message_ignores_link_to_tinki_message_without_text_mention`, `test_on_message_ignores_preview_mention_after_discord_link`, `test_on_message_ignores_unmentioned_link_to_non_tinki_message`, `test_on_message_ignores_hard_stop_unmentioned_tinki_link` |
| Replying to tracked random AI messages | `test_on_message_ignores_reply_ping_to_tracked_random_ai_message_without_text_mention`, `test_on_message_replies_to_tracked_random_ai_reply` |
| Addressed replies to ordinary messages | `test_on_message_handles_addressed_untracked_reply`, `test_on_message_handles_addressed_reply_when_reference_unavailable`, `test_on_message_passes_reply_context_to_grounded_reply`, `test_on_message_ignores_unaddressed_untracked_reply`, `test_on_message_chains_previous_response_id_on_reply_and_retries_if_expired` |
| AI memory/context grounding | `test_memory_context_does_not_fallback_to_unrelated_user_memory`, `test_memory_context_allows_fallback_only_for_explicit_memory_lookup`, `test_update_memory_state_does_not_store_gaslighting_corrections_as_topics`, `test_relevant_history_does_not_fallback_to_stale_last_messages`, `test_relevant_history_ignores_gaslighting_corrections_even_with_overlap` |
| OpenAI model routing and request compatibility | `test_create_chat_completion_uses_completion_token_limit_for_reasoning_models` and `test_gpt_wrap_fact_offloads_sync_openai_call_to_thread` in `tests/test_ai_brain_and_context.py`; `test_sync_model_calls_preserve_content_and_normalize_parameters`, `test_async_model_call_preserves_json_output_contract`, `test_explicit_reasoning_removes_incompatible_sampling_without_mutating_input`, `test_fact_flavor_does_not_repeat_or_replace_verified_answer`, and model override coverage in `tests/test_openai_models.py` |

## Automatic Troubleshooting Context

Automatic troubleshooting lookup is covered by
`test_addressed_computer_troubleshooting_automatically_gathers_context` and
`test_unaddressed_main_channel_followup_stays_silent` in `tests/test_ai_cog.py`.
`test_verified_fact_flavor_keeps_tinki_gnome_identity` covers identity cleanup on
deterministic fact replies, including model-generated flavor.
`tests/test_troubleshooting_context.py` covers cross-channel named-person reports,
requester and bot permissions, access revocation, stale and other-server messages,
timeouts, direct messages, addressed routing, and source links.
Interactive follow-ups are covered by
`test_troubleshooting_reply_without_ping_uses_active_session` and
`test_anyone_can_answer_pending_troubleshooting_without_ping_or_reply` and
`test_troubleshooting_first_reply_explains_how_to_answer` in
`tests/test_ai_cog.py`. Standalone production coverage in
`tests/test_troubleshooting_context.py` checks retained symptoms/answers, short
one-question replies, silent unrelated/expired/foreign-user messages, command
exclusion, stopping, duplicate in-flight replies, and permission revocation
before and during generation. `test_anyone_can_answer_whippys_troubleshooting_question`
reproduces Lhea's screenshot with Whippy, Lhea, and another helper using Reply or
ordinary chat. `test_channel_answer_window_stays_narrow` checks the two-minute
window, unrelated answers, stale references, wrong channels/servers, and ambiguous
conversations. `test_joining_subject_must_also_have_access_to_context_sources`
checks source access for a joining participant. Other reply-ping behavior remains unchanged.
Historical attempted checks are covered by
`test_old_completed_checks_and_results_are_not_buried_by_recent_crashes`,
`test_prior_suggestion_is_not_labeled_as_a_completed_attempt`,
`test_not_retried_recently_preserves_earlier_failed_attempt`,
`test_historical_short_answers_keep_the_referenced_check_context`, and
`test_history_skips_unrelated_attempts_beside_pc_discussion` /
`test_history_skips_old_pc_game_chatter_without_a_troubleshooting_report` in the standalone
context tests. Retrieval still checks permissions, stale and foreign-server
messages, scan/excerpt limits, and partial results on timeout.
`test_mentioned_person_with_ongoing_issues_matches_reports_by_user_id` reproduces
the mentioned-person wording in the latest screenshot. Queued/partial and busy
lookups are covered by `test_queued_lookup_retains_partial_reports_after_scan_timeout`
and `test_busy_history_lookup_does_not_start_another_scan`.
`TestAIContextGathering.test_mentioned_computer_help_keeps_partial_history_for_generation`
checks that those partial reports reach the AI listener's generation step.

## Channel Historian

| Behavior | Direct tests |
| --- | --- |
| `!lore <topic>` and earlier dates | `test_lore_command_preserves_earlier_date`, `test_lore_passes_requested_earlier_date_to_discord`, shared command smoke test |
| `!recap [days]` | `test_recap_command_rejects_invalid_window`, `test_recap_passes_bounded_time_window_to_discord`, shared command smoke test |
| Addressed natural history requests | `test_on_message_routes_history_request_to_historian`, `test_on_message_does_not_run_historian_without_address`, `test_historian_request_in_tracked_reply_uses_historian` |
| Permissions and channel isolation | `test_requires_both_user_and_bot_history_permissions`, `test_dm_does_not_fetch_history`, `test_scan_stays_in_channel_and_excludes_bots_commands_and_request`, `test_permission_loss_prevents_publishing_history` |
| Evidence and retrieval limits | `test_invalid_model_sources_fail_closed`, `test_invalid_or_unavailable_ai_falls_back_to_real_quotes`, `test_scan_enforces_message_cap`, `test_timeout_retains_partial_results_and_marks_coverage`, `test_lore_includes_nearby_replies_but_not_distant_unrelated_messages` |

Helper and cog coverage lives in `tests/test_channel_history.py`; listener routing
lives in `tests/test_ai_listeners.py`, and command registration/smoke coverage in `tests/test_command_smoke.py`.

## Muse Bridge

| Behavior | Direct tests |
| --- | --- |
| `!muse [n]` | `test_muse_command_shows_latest_notes_compactly`, `test_muse_command_clamps_count_and_is_owner_only`, `test_unconfigured_cog_stays_idle`, shared command smoke test |
| Mailbox -> `#muse` polling | `test_first_run_sets_newest_id_without_backfill`, `test_first_run_with_empty_mailbox_starts_at_zero`, `test_poll_posts_new_notes_as_embeds_and_persists`, `test_fetch_errors_back_off_without_crashing`, `test_missing_channel_holds_notes` |
| `#muse` -> mailbox (Whiptail only) | `test_inbound_owner_message_posts_and_is_not_echoed`, `test_inbound_failure_reacts_and_replies`, `test_inbound_too_long_is_rejected_before_post`, `test_inbound_ignores_non_bridge_messages` |
| Labels, splitting, HTTP client, AI exclusion, startup line | `test_sender_labels`, `test_split_note_text_respects_embed_limit`, `test_build_note_embeds_long_note_has_part_footers`, `test_http_client_builds_urls_and_hides_token_in_errors`, `test_ai_cog_ignores_muse_channel`, `test_admin_startup_status_line_reports_muse_state` |

## Studio Watchdog

| Behavior | Direct tests |
| --- | --- |
| `!studiohealth`, JSON and streamed responses | `test_studiohealth_completes_mcp_handshake` |
| Outages, recovery and persistence | `test_ollama_recovery_requires_known_status`, `test_tool_error_is_not_healthy_and_does_not_echo_server_text`, `test_corrupt_watchdog_state_falls_back_to_defaults` |

## Admin

| Command | Direct tests |
| --- | --- |
| `!restart` | `test_restart_sends_message_and_invokes_systemctl` |
| `!deploy` | `test_deploy_dirs_excludes_repo_only_branding_assets`, `test_deploy_reports_check_without_aws_cost_message`, `test_deploy_aborts_truncated_archive`, `test_deploy_fails_when_archive_extracts_no_root_directory`, `test_deploy_success_requests_service_restart` (success and dependency-failure retry; pinned archive and marker ordering) |
| `!awscost` | `test_awscost_command_sends_summary`, `test_awscost_command_denies_non_whiptail` |
| `!statusreport` | `test_statusreport_command_denies_non_whiptail`, `test_statusreport_command_sends_summary_and_attachment` |
| `!runtests` | `test_runtests_reports_start_and_summary` |
| `!testurls` | `test_testurls_reports_each_result_and_summary` |

## Bowling

| Command | Direct tests |
| --- | --- |
| `!pb` | `test_pb_empty_scores`, `test_pb_returns_max` |
| `!avg` | `test_avg_empty_scores`, `test_avg_correct_value` |
| `!median` | `test_median_odd_list`, `test_median_even_list`, `test_median_empty_scores` |
| `!all` | `test_all_scores_splits_long_output` |
| `!delete` | `test_delete_score_reports_multiple_matches` |
| `!add` | `test_add_score_reports_invalid_timestamp` |
| `!bowlinggraph` | `test_graph_scores_sends_generated_file`, `test_graphs_report_empty_scores` |
| `!bowlingdistgraph` | `test_distribution_graph_sends_generated_file`, `test_graphs_report_empty_scores` |

## Emotes

| Command | Direct tests |
| --- | --- |
| `!spinny` | `test_spinny_activate_stores_user_id` |
| `!stopspinny` | `test_stopspinny_removes_user_by_mention`, `test_stopspinny_not_found_sends_error` |
| `!silentspinny` | `test_silentspinny_denied_for_non_whiptail` |
| `!allemotes` | `test_allemotes_reports_empty_server_list`, `test_allemotes_starts_menu_for_guild_emojis`, `test_allemotes_includes_locked_and_vault_emotes` |
| `!vaultemotes` | `test_vaultemotes_reports_empty_and_lists_entries` |
| `!syncemotes` | `test_syncemotes_archives_active_and_boost_locked_guild_emojis`, `test_backfill_server_media_harvests_historical_emotes_reactions_and_frequent_gifs` |
| `!saveemote` | `test_saveemote_bulk_archives_nitro_custom_emojis`, `test_saveemote_saves_custom_alias_from_url` |
| `!deleteemote` | `test_deleteemote_checks_permissions_and_removes_entry` |
| `!topgifs` | `test_frequent_gifs_auto_promote_on_second_use_and_work_via_topgifs_fgif_and_dollar_alias` |
| `!fgif` | `test_frequent_gifs_auto_promote_on_second_use_and_work_via_topgifs_fgif_and_dollar_alias` |
| `!savegif` | `test_savegif_pins_replied_gif_for_immediate_dollar_lookup` |
| `!emote` | `test_emote_command_opens_picker_for_single_result`, `test_emote_command_opens_picker_for_single_exact_match`, `test_emote_command_rejects_invalid_x_size`, `test_7tv_picker_save_button_stores_emote_in_vault`, plus the 7TV browser helper tests |

## Reminders

Delivery-loop regression coverage: `test_same_time_reminder_failure_remains_pending_and_retries`
keeps two reminders for the same user/time independent across delivery failure, cleanup, and retry.

| Command | Direct tests |
| --- | --- |
| `!remind` | `test_remind_shows_usage` |
| `!remindme` | `test_remindme_without_entries_reports_none`, `test_remindme_lists_upcoming_and_past`, `test_remindme_relative_time_creates_reminder_with_reply_link`, `test_remindme_in_dm_uses_at_me_link`, `test_remindme_invalid_time_unit_reports_error` |
| `!deletereminder` | `test_deletereminder_deletes_owned_reminder`, `test_deletereminder_reports_missing_reminder` |
| `!currenttime` | `test_currenttime_returns_timestamp_string` |

## Tracking

| Command | Direct tests |
| --- | --- |
| `!sussy` | `test_count_commands_report_totals` |
| `!sussygraph` | `test_sussy_graph_sends_generated_file` |
| `!explode` | `test_count_commands_report_totals`, `test_dm_message_and_explode_command_handle_missing_guild` |
| `!explodegraph` | `test_explode_graph_accepts_mixed_naive_and_aware_timestamps` |
| `!grindcount` | `test_count_commands_report_totals` |
| `!grindgraph` | `test_grind_graph_sends_generated_file` |

## Uma

| Command | Direct tests |
| --- | --- |
| `!gacha` | `test_gacha_deletes_non_ssr_results_after_timeout`, `test_gacha_sends_ssr_media_for_ssr_hits`, `test_gacha_adds_repull_reaction`, `test_gacha_reaction_repulls_same_count` |
| `!pity` | `test_pity_command_displays_bar_and_remaining_pulls` |
| `!uma` | `test_uma_assign_uses_target_member_and_rarity_prefix` |
| `!race` | `test_race_requires_at_least_two_members`, `test_race_sends_narration_and_gif`, `test_race_recovers_when_openai_raises` |
| `!umagif` | `test_umagif_sends_fallback_when_giphy_empty`, `test_umagif_sends_gif_when_available` |

## Utility

| Command | Direct tests |
| --- | --- |
| `!purge` | `test_purge_denies_non_whiptail`, `test_purge_deletes_matching_messages` |
| `!gif` | `test_gif_command_sends_url_from_giphy` |
| `!random` | `test_random_command_reports_no_pins` |
| `!roulette` | `test_roulette_command_sends_url_from_giphy` |
| `!cat` | `test_cat_command_sends_embed_image` |
| `!dog` | `test_dog_command_reports_unexpected_api_payload` |
| `!dogbark` | `test_dogbark_command_sends_figlet_bark` |
| `!ss` | `test_ss_command_sends_static_image_url` |
| `!github` | `test_github_command_sends_repo_url` |
| `!changelog` | `test_changelog_command_uses_entries`, `test_changelog_command_handles_empty_results` |
| `!commands` | `test_commands_dm_mentions_current_reminder_and_retired_commands`, `test_commands_handles_dm_forbidden` |
| `!selfhealstatus`, `!rollbackfix`, auto self-heal, `@Tinki-bot` code-change requests | `tests/test_self_heal.py` (`TestSelfHealerHelpers`, `TestSelfHealCog`) |
| retired server placeholders | `test_retired_server_commands_send_removed_message` |
