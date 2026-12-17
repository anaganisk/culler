# Safety rules and the tests that pin them

One row per rule in `docs/SAFETY.md`, in its order. Files: `H` = `tests/test_safety_holding.py`, `M` = `tests/test_safety_move.py`, `P` = `tests/test_safety_plan.py`, `R` = `tests/test_safety_read_only.py`, `S` = `tests/test_scan.py`, `F` = `tests/test_fixture_library.py`, `K` = `tests/test_marks.py`, `N` = `tests/test_safety_notices.py`, `I` = `tests/test_instance.py`.

| Rule | Tests |
|---|---|
| Reading 1: scanning and analysis only read | R `test_scan_analyse_group_never_write_inside_the_library`; S `test_scan_never_writes_to_the_library`, `test_rescan_unchanged_touches_nothing` |
| Reading 1: writes only to the holding area or XMP sidecars | Holding writes: M `test_moves_into_holding_keeping_relative_paths`, `test_untouched_files_untouched`. XMP sidecar writing is not built yet, so no test (nothing writes sidecars) |
| Reading 2: symlinks not followed when scanning | S `test_skips` (skipped links), `test_catalogues_exactly_the_expected_files`; F `test_symlinks` (the fixture really contains links). The `walk.py` rules are covered through these scan tests; `tests/test_walk.py` has no link-specific test |
| Plan: nothing moves | P `test_plan_moves_nothing`, `test_plan_lists_every_file_of_a_pair_and_its_sidecars` |
| Block: marked Keep | P `test_keeper_is_blocked`; M `test_marked_keep_or_held_after_plan_is_skipped`; K `test_set_and_clear` |
| Block: file changed (size or time) | P `test_changed_file_is_blocked`; M `test_file_edited_after_plan_is_skipped` |
| Block: file missing | P `test_missing_file_is_blocked` |
| Block: path is a symlink | P `test_symlinked_file_is_blocked`, `test_symlinked_parent_folder_is_blocked`, `test_symlinked_folder_inside_the_library_is_blocked`; M `test_file_swapped_for_symlink_after_plan_is_skipped` |
| Block: resolves outside the library | P `test_catalog_path_escaping_the_library_is_blocked`, `test_safe_path_rejects_bad_relative_paths`, `test_safe_path_accepts_a_plain_path_and_rejects_a_moved_root`; M `test_folder_swapped_for_symlink_to_outside_after_plan_is_skipped` |
| Block: last photo in its stack | P `test_last_photo_in_a_stack_is_blocked`, `test_photos_in_no_stack_are_never_last_in_stack`; M `test_last_in_stack_is_checked_again` |
| Block: already in the holding area | P `test_held_photo_is_blocked`; M `test_marked_keep_or_held_after_plan_is_skipped` |
| Confirm: user types the number | M `test_wrong_count_expired_reused_unknown_plan_refused` |
| Confirm: plan is single-use | M `test_wrong_count_expired_reused_unknown_plan_refused`, `test_same_plan_confirmed_concurrently_moves_once`, `test_same_plan_racing_past_the_checks_still_moves_once`; P `test_plan_ids_are_unguessable_and_stored` |
| Confirm: expires after 15 minutes | M `test_wrong_count_expired_reused_unknown_plan_refused` |
| Confirm: every check re-run against the disk | M `test_file_edited_after_plan_is_skipped`, `test_file_swapped_for_symlink_after_plan_is_skipped`, `test_folder_swapped_for_symlink_to_outside_after_plan_is_skipped`, `test_last_in_stack_is_checked_again`, `test_marked_keep_or_held_after_plan_is_skipped`, `test_folder_swapped_for_link_just_before_its_rename_is_skipped`, `test_file_edited_just_before_its_rename_is_skipped`, `test_second_file_changed_mid_photo_puts_the_first_back`, `test_batch_folder_swapped_for_link_before_a_rename_moves_nothing_out`, `test_holding_folder_symlink_refused` |
| Confirm: a copy that stays holds every file of the photo, is re-hashed and must match | M `test_copy_rehash_mismatch_skips_photo`, `test_copy_that_matches_moves`, `test_no_copy_would_stay_skips_photo`, `test_copy_in_the_same_batch_is_not_a_stayer`, `test_stayer_is_the_keeper_first`, `test_a_copy_must_cover_every_file_of_the_photo`, `test_a_copy_that_covers_the_photo_still_moves`, `test_copy_check_hashes_the_stayer_once_and_trusts_the_leaving_hash` |
| Confirm: one failure skips only that photo | M `test_one_failure_skips_that_photo_only` |
| Move: rename into `.culler-holding/<batch>/`, relative paths kept | M `test_moves_into_holding_keeping_relative_paths`, `test_never_overwrites_in_holding`, `test_move_no_clobber`, `test_nothing_to_move_makes_no_batch`; P `test_unicode_and_space_paths_plan_fine` |
| Move: a failed file puts that photo's moved files back | M `test_failed_second_file_puts_first_back`, `test_second_file_changed_mid_photo_puts_the_first_back` |
| Move: interrupted batch is recovered, never forgotten | M `test_recover_counts_a_fully_moved_photo_as_held`, `test_recover_leaves_a_file_in_holding_when_its_place_is_taken`, `test_recover_with_nothing_held_marks_the_batch_restored`, `test_confirm_recovers_an_interrupted_batch_first`, `test_recover_leaves_a_batch_alone_when_holding_is_a_link`, `test_recover_puts_back_all_or_nothing_of_a_photo`, `test_failed_put_back_stops_the_batch_for_recovery`, `test_recover_never_forgets_when_the_library_is_unreachable`, `test_recover_waits_when_a_file_is_in_neither_place`, `test_recover_rolls_a_failed_put_back_into_holding`, `test_recover_doesnt_move_a_changed_file_forward`, `test_recovery_failure_in_one_batch_doesnt_wedge_the_library`; H `test_recover_keeps_a_held_photo_whose_file_vanished_from_holding` |
| Move: journal before and after | M `test_journal_before_and_after` |
| Empty: user types `empty` | H `test_empty_requires_typing_empty` |
| Empty: Trash by default | H `test_empty_sends_to_trash_by_default`, `test_default_trash_is_send2trash` |
| Empty: permanent is an opt-in | H `test_empty_permanent_unlinks` |
| Empty: only paths inside `.culler-holding` | H `test_empty_refuses_paths_outside_holding`, `test_empty_refuses_a_journal_path_out_of_the_batch_without_links`, `test_empty_refuses_a_folder_in_holding_turned_link`, `test_empty_refuses_when_the_holding_folder_is_a_link`, `test_empty_refuses_an_odd_file`, `test_empty_refuses_a_link_that_stays_inside_the_batch`, `test_empty_checks_each_file_again_right_before_removing_it`, `test_empty_never_touches_a_file_that_reappeared` |
| Empty: never removes the rest of a photo that is partly back where it was | H `test_empty_refuses_a_photo_partly_moved_back_by_hand` |
| Empty: failures and restarts | H `test_empty_trash_failure_mid_photo`, `test_empty_resumes_after_a_crash_mid_photo`, `test_empty_leaves_unsettled_photo_untouched`, `test_empty_reports_a_held_photo_recovery_couldnt_settle`, `test_empty_keeps_folders_that_arent_empty`, `test_empty_unknown_batch`, `test_empty_checks_the_file_is_really_gone`, `test_rows_of_an_emptied_photo_dont_lock_the_batch` |
| Held photos: analysis leaves them alone until they are put back | H `test_analysis_skips_photos_in_the_holding_area` |
| Undo: Put them back restores exact paths | H `test_put_back_restores_exact_paths_and_bytes`, `test_put_back_recreates_missing_folder`, `test_put_back_only_the_photos_asked_for`, `test_round_trip_rescan_and_regroup`, `test_batches_lists_held_newest_first` |
| Undo: name reappeared, photo not restored, reason given | H `test_put_back_skips_photo_whose_name_reappeared`, `test_put_back_checks_the_place_again_right_before_the_rename` |
| Undo: all or nothing per photo, safe on failure | H `test_put_back_is_all_or_nothing_per_photo`, `test_put_back_undo_that_fails_needs_recovery`, `test_put_back_checks_every_holding_file_before_moving_any`, `test_put_back_refuses_a_folder_turned_link`, `test_put_back_never_follows_a_folder_turned_link_mid_photo`, `test_put_back_refuses_a_link_in_holding`, `test_put_back_leaves_unsettled_photo_untouched`, `test_put_back_reports_a_held_photo_recovery_couldnt_settle`, `test_put_back_reports_a_photo_with_files_gone_from_holding`, `test_history_rows_of_a_restored_photo_dont_lock_the_batch`; M `test_put_back_never_follows_a_folder_turned_link` |
| Stuck states have a plain message (notices), and finding them changes nothing | N `test_waiting_batch_unreachable`, `test_waiting_batch_holding_is_a_link`, `test_waiting_batch_other`, `test_name_taken_notice`, `test_partly_back_notice`, `test_files_gone_notice`, `test_no_notices_for_a_healthy_library`, `test_notices_never_change_anything`, `test_notices_order_is_stable` |
| A file Culler isn't allowed to read is blocked with its own reason | P `test_permission_error_has_its_own_reason`; M `test_unreadable_copy_has_its_own_reason`; H `test_put_back_and_empty_say_when_a_held_file_cant_be_read` |
| One Culler per data folder (so one mover per catalog) | I `test_second_process_is_refused`, `test_lock_is_freed_when_the_holder_dies`, `test_reentrant_in_one_process`, `test_two_catalogs_same_folder_one_process`, `test_catalog_refused_when_another_process_holds_it`, `test_catalog_close_releases`, `test_unwritable_data_folder_gives_a_clear_error`, `test_cli_refuses_a_second_instance` |
| Never: delete or move a file not in the catalog | P `test_orphan_sidecar_never_planned`, `test_photo_from_another_library_is_blocked`; M `test_untouched_files_untouched`; H `test_put_back_never_moves_a_file_paired_to_a_held_photo`, `test_empty_refuses_an_odd_file` |
| Never: act on a plan the user didn't confirm | M `test_wrong_count_expired_reused_unknown_plan_refused`, `test_two_plans_confirmed_at_once_dont_disturb_each_other`; P `test_a_plan_with_nothing_movable_is_still_stored`. The "in the UI" half is Phase 5 |
| Never: remove from a cloud source | Phase 10, no code yet |
| Never: run removal code in tests outside a temp directory | `tests/test_fixture_library.py::test_library_is_in_temp`, `tests/test_paths.py::test_tests_use_temp_home`; safety tests build libraries under `tmp_path` and call `assert_in_temp` |
| Local server: binds to 127.0.0.1, Host check, per-launch token | Phase 5, not built yet |

## Rules with no test

- Reading 1, XMP sidecars when the user turned that on: the feature doesn't exist yet. Nothing writes sidecars, and `test_scan_analyse_group_never_write_inside_the_library` proves nothing else is written.
- Reading 2 has no link-specific case in `tests/test_walk.py`; links are pinned through the scan tests listed above.
- "Confirmed by the user in the UI": the engine side (typed count, single-use plan) is tested. The UI half comes with Phase 5/6.
