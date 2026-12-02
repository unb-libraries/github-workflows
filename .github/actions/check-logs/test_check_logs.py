#!/usr/bin/env python3
"""Regression tests for check_logs.py.

The fixtures are verbatim docker-compose captures from real Drush runs, ported from
dockworker's test/log_classifier_test.php, including the "<slug>  | " prefix.

Run from this directory: python3 -m unittest -v test_check_logs.py
"""

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import check_logs

SCHEMA_SINGLE_LINE = 'loyalist-lib-unb-ca  |  [warning] Schema errors for views.settings with the following errors: views.settings:skip_cache missing schema. These errors mean there is configuration that does not comply with its schema. This is not a fatal error, but it is recommended to fix these issues. For more information on configuration schemas, check out <a href="https://www.drupal.org/docs/drupal-apis/configuration-api/configuration-schemametadata">the documentation</a>.'

SCHEMA_WRAPPED = """\
loyalist-lib-unb-ca  | >  [warning] Message: Schema errors for views.settings with the following errors:
loyalist-lib-unb-ca  | > views.settings:skip_cache missing schema. These errors mean there is
loyalist-lib-unb-ca  | > configuration that does not comply with its schema. This is not a fatal
loyalist-lib-unb-ca  | > error, but it is recommended to fix these issues. For more information on
loyalist-lib-unb-ca  | > configuration schemas, check out the documentation [1].
loyalist-lib-unb-ca  | >
loyalist-lib-unb-ca  | > [1] https://www.drupal.org/docs/drupal-apis/configuration-api/configuration-schemametadata"""

REQUIREMENTS = "loyalist-lib-unb-ca  |  // Requirements check reports errors. Do you wish to continue?: yes."

NOTICE_ERRORS = 'loyalist-lib-unb-ca  |  [notice] Module jquery_scrollup has an entry in the system.schema key/value storage, but is missing. <a href="https://www.drupal.org/node/3137656">More information about this error</a>.'

UPDB_PREVIEW = """\
loyalist-lib-unb-ca  |  // Requirements check reports errors. Do you wish to continue?: yes.
loyalist-lib-unb-ca  |
loyalist-lib-unb-ca  |  ------------------------ ----------- ------- ----------------
loyalist-lib-unb-ca  |   Module                   Update ID   Type    Description
loyalist-lib-unb-ca  |  ------------------------ ----------- ------- ----------------
loyalist-lib-unb-ca  |   file   add_playsinline   post-update   Adds a value for playsinline. This was rolled back due to a
loyalist-lib-unb-ca  |                                                  bug and is kept only to prevent errors when updating.   @see
loyalist-lib-unb-ca  |   views   table_css_class   post-update   Adds a default table CSS class.
loyalist-lib-unb-ca  |  ------------------------ ----------- ------- ----------------
loyalist-lib-unb-ca  |
loyalist-lib-unb-ca  |  // Do you wish to run the specified pending updates?: yes.
loyalist-lib-unb-ca  | >  [notice] Update started: file_post_update_add_playsinline
loyalist-lib-unb-ca  | >  [notice] Update completed: file_post_update_add_playsinline"""

REAL_ERROR = "loyalist-lib-unb-ca  | >  [error] Drupal\\Core\\Database\\DatabaseExceptionWrapper: boom"
MARKERLESS_ERROR = "loyalist-lib-unb-ca  | ERROR 1064 (42000): You have a syntax error"
FAILED_WITH_ERRORS = "loyalist-lib-unb-ca  | Deployment failed with errors:"
PHP_FATAL = "loyalist-lib-unb-ca  | PHP Fatal error:  Uncaught Error: boom"


class DrupalProfileTest(unittest.TestCase):
    def setUp(self):
        self.errors, self.exceptions = check_logs.load_patterns("drupal")

    def assertFatal(self, log, expected):
        error_lines, _ = check_logs.check(log, self.errors, self.exceptions)
        self.assertEqual(bool(error_lines), expected, error_lines)

    def test_schema_warning_single_line(self):
        self.assertFatal(SCHEMA_SINGLE_LINE, False)

    def test_schema_warning_wrapped_block(self):
        self.assertFatal(SCHEMA_WRAPPED, False)

    def test_schema_warning_bare_wrap_tail(self):
        # Drush wraps "...with the following\nerrors:", leaving a bare "errors:" line.
        self.assertFatal("loyalist-lib-unb-ca  |  errors:", False)
        self.assertFatal("errors:", False)
        # Matches dockworker 6.x: the exception does not cover the "| > " prefix.
        self.assertFatal("loyalist-lib-unb-ca  | > errors:", True)

    def test_drush_requirements_auto_continue(self):
        self.assertFatal(REQUIREMENTS, False)

    def test_notice_mentioning_error(self):
        self.assertFatal(NOTICE_ERRORS, False)

    def test_updb_preview_table(self):
        self.assertFatal(UPDB_PREVIEW, False)

    def test_updb_preview_then_real_error(self):
        self.assertFatal(UPDB_PREVIEW + "\nloyalist-lib-unb-ca  | >  [error] Update failed: kaboom", True)

    def test_updb_preview_cap(self):
        # A preview that never confirms stops suppressing after the cap.
        header = "  Module   Update ID   Type    Description"
        filler = ["  row"] * (check_logs.UPDB_PREVIEW_LINE_CAP + 1)
        self.assertFatal("\n".join([header] + filler + ["Fatal error: boom"]), True)

    def test_real_error_line(self):
        self.assertFatal(REAL_ERROR, True)

    def test_markerless_db_error(self):
        self.assertFatal(MARKERLESS_ERROR, True)

    def test_markerless_failed_with_errors(self):
        self.assertFatal(FAILED_WITH_ERRORS, True)

    def test_markerless_php_fatal(self):
        self.assertFatal(PHP_FATAL, True)

    def test_zero_failed_needs_leading_space(self):
        self.assertFatal("Processed 12 items (12 created, 0 updated, 0 failed)", False)
        self.assertFatal("Processed 12 items (12 created, 10 failed)", True)

    def test_ansi_colours_do_not_hide_markers(self):
        self.assertFatal("\x1b[33m[warning]\x1b[0m something failed", False)

    def test_warning_collection(self):
        _, warnings = check_logs.check(SCHEMA_WRAPPED, self.errors, self.exceptions)
        self.assertEqual(len(warnings), 1)

    def test_warnings_are_deduplicated(self):
        log = "[warning] same thing\n  [warning] same thing  \n[warning] other"
        _, warnings = check_logs.check(log, self.errors, self.exceptions)
        self.assertEqual(warnings, ["[warning] same thing", "[warning] other"])


class GenericProfileTest(unittest.TestCase):
    def test_no_exceptions_apply(self):
        errors, exceptions = check_logs.load_patterns("generic")
        self.assertIsNone(exceptions)
        error_lines, _ = check_logs.check(REQUIREMENTS, errors, exceptions)
        self.assertTrue(error_lines)

    def test_extra_exceptions(self):
        errors, exceptions = check_logs.load_patterns("generic", "known noise\n\nother noise\n")
        error_lines, _ = check_logs.check("known noise: failed\nreal failure", errors, exceptions)
        self.assertEqual(error_lines, ["real failure"])


class PatternTest(unittest.TestCase):
    def test_invalid_extra_exception_is_reported_with_line(self):
        with self.assertRaises(check_logs.PatternError) as ctx:
            check_logs.load_patterns("generic", "fine\nbad(")
        self.assertIn("extra-exceptions line 2", str(ctx.exception))
        self.assertIn("'bad('", str(ctx.exception))

    def test_invalid_rules_file_is_reported_with_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "core.errors").write_text("# comment\nfine\nbroken[\n", encoding="utf-8")
            with mock.patch.object(check_logs, "RULES_DIR", Path(tmp)):
                with self.assertRaises(check_logs.PatternError) as ctx:
                    check_logs.load_patterns("generic")
        self.assertIn("rules/core.errors line 3", str(ctx.exception))

    def test_empty_pattern_rejected(self):
        with self.assertRaises(check_logs.PatternError):
            check_logs.compile_alternation([(1, "  ")], "test")

    def test_each_pattern_is_grouped(self):
        # A stray top-level '|' stays inside its own group instead of matching everything.
        compiled = check_logs.compile_alternation([(1, "a"), (2, "b|")], "test")
        self.assertEqual(compiled.pattern, "(?:a)|(?:b|)")
        _, exceptions = check_logs.load_patterns("generic", "known noise")
        self.assertIsNone(exceptions.search("PHP Fatal error: boom"))

    def test_no_patterns_compiles_to_none(self):
        self.assertIsNone(check_logs.compile_alternation([], "test"))

    def test_well_known_matches_a_literal_dot_only(self):
        errors, exceptions = check_logs.load_patterns("drupal")
        error_lines, _ = check_logs.check(
            "GET /.well-known/acme-challenge failed\nGET /xwell-known failed", errors, exceptions)
        self.assertEqual(error_lines, ["GET /xwell-known failed"])

    def test_successful_access_log_lines_are_excepted(self):
        errors, exceptions = check_logs.load_patterns("drupal")
        lines = [
            ACCESS_LOG,
            '1.2.3.4 - - [x] "GET /search?q=failed HTTP/1.1" 304 - "-" "UA"',
            '1.2.3.4 - - [x] "GET /search?q=error HTTP/2.0" 500 12 "-" "UA"',
            '1.2.3.4 - - [x] "GET /fatal HTTP/1.1" 404 12 "-" "UA"',
        ]
        error_lines, _ = check_logs.check("\n".join(lines), errors, exceptions)
        self.assertEqual(error_lines, lines[2:])

    def test_main_reports_invalid_pattern(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt") as log:
            log.write("all good\n")
            log.flush()
            argv = ["check_logs.py", log.name, "--extra-exceptions", "bad("]
            out = io.StringIO()
            with mock.patch("sys.argv", argv), contextlib.redirect_stdout(out):
                self.assertEqual(check_logs.main(), 1)
        self.assertIn("::error title=Invalid pattern::extra-exceptions line 1", out.getvalue())


ACCESS_LOG = (
    '166.48.231.12 - - [02/Dec/2026:21:58:33 +0000] "GET /bibliography?f%5B0%5D=collection'
    + "x" * 300
    + '&topic_names=Judicial%20error HTTP/1.1" 200 34904 "-" "Mozilla/5.0"'
)


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.errors, _ = check_logs.load_patterns("generic")

    def test_excerpt_marks_the_first_match(self):
        self.assertEqual(
            check_logs.excerpt("PHP Fatal error: boom", self.errors), "PHP >>Fatal<< error: boom")

    def test_excerpt_trims_long_lines_around_the_match(self):
        result = check_logs.excerpt(ACCESS_LOG, self.errors)
        self.assertIn("Judicial%20>>error<< HTTP/1.1", result)
        self.assertTrue(result.startswith("..."))
        self.assertLess(len(result), 2 * check_logs.EXCERPT_CONTEXT + 20)

    def test_excerpt_strips_ansi_colours(self):
        self.assertEqual(check_logs.excerpt("\x1b[31mERROR\x1b[0m x", self.errors), ">>ERROR<< x")

    def test_report_caps_the_excerpts(self):
        headline, excerpts = check_logs.error_report(["failed"] * 12, self.errors)
        self.assertEqual(len(excerpts), check_logs.EXCERPT_LIMIT)
        self.assertIn("12 line(s)", headline)
        self.assertIn("first 10", headline)

    def test_annotation_data_escapes_workflow_command_characters(self):
        self.assertEqual(check_logs.annotation_data("50%\r\nx"), "50%25%0D%0Ax")

    def test_main_reports_excerpts(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            log, output, summary = tmp / "log.txt", tmp / "output", tmp / "summary"
            log.write_text("all good\n" + ACCESS_LOG + "\nunable to connect\n", encoding="utf-8")
            env = {"GITHUB_OUTPUT": str(output), "GITHUB_STEP_SUMMARY": str(summary)}
            out = io.StringIO()
            with mock.patch("sys.argv", ["check_logs.py", str(log)]), \
                    mock.patch.dict("os.environ", env), contextlib.redirect_stdout(out):
                self.assertEqual(check_logs.main(), 1)
            annotation = next(l for l in out.getvalue().splitlines() if l.startswith("::error"))
            self.assertIn("2 line(s) matched", annotation)
            self.assertIn("Judicial%2520>>error<<", annotation)
            self.assertIn("%0A>>unable<< to connect", annotation)
            self.assertIn(ACCESS_LOG, out.getvalue())
            outputs = output.read_text(encoding="utf-8")
            self.assertIn("error-count=2\n", outputs)
            self.assertIn(">>unable<< to connect\n", outputs)
            self.assertIn("Judicial%20>>error<<", summary.read_text(encoding="utf-8"))

    def test_main_reports_zero_errors_in_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            log, output = tmp / "log.txt", tmp / "output"
            log.write_text("all good\n", encoding="utf-8")
            with mock.patch("sys.argv", ["check_logs.py", str(log)]), \
                    mock.patch.dict("os.environ", {"GITHUB_OUTPUT": str(output)}), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(check_logs.main(), 0)
            self.assertIn("error-count=0\n", output.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
