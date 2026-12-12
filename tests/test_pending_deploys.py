from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import pending_deploys as pd  # noqa: E402

MEDIA_DIFF = """\
@@ -10,3 +10,3 @@
-    image: ghcr.io/linuxserver/sonarr:4.0.15@sha256:aaaa
+    image: ghcr.io/linuxserver/sonarr:4.0.16@sha256:bbbb
     restart: unless-stopped
-    image: ghcr.io/linuxserver/qbittorrent:5.3.1@sha256:cccc
+    image: ghcr.io/linuxserver/qbittorrent:5.3.1@sha256:dddd
"""


class ChangedImagesTest(unittest.TestCase):
    def test_reads_only_added_image_lines(self) -> None:
        self.assertEqual(
            pd.changed_images(MEDIA_DIFF),
            [
                "ghcr.io/linuxserver/qbittorrent:5.3.1@sha256:dddd",
                "ghcr.io/linuxserver/sonarr:4.0.16@sha256:bbbb",
            ],
        )

    def test_keeps_one_reference_per_image_repository(self) -> None:
        diff = (
            "+    image: ghcr.io/immich-app/immich-server:v1@sha256:1111\n"
            "+    image: ghcr.io/immich-app/immich-server:v2@sha256:2222\n"
        )
        self.assertEqual(pd.changed_images(diff), ["ghcr.io/immich-app/immich-server:v2@sha256:2222"])

    def test_ignores_unchanged_and_non_image_lines(self) -> None:
        self.assertEqual(pd.changed_images("     image: redis:7@sha256:eeee\n+pids_limit: 256\n"), [])


class ComposePathTest(unittest.TestCase):
    def test_any_file_in_a_stack_directory_is_deployable(self) -> None:
        self.assertEqual(pd.split_compose_path("compose/caddy-cloudflare/home.caddy.j2"), ("caddy-cloudflare", "home.caddy.j2"))
        self.assertEqual(pd.split_compose_path("compose/jupyter/.env.j2"), ("jupyter", ".env.j2"))
        self.assertEqual(pd.split_compose_path("compose/media/compose.yaml"), ("media", "compose.yaml"))
        self.assertEqual(pd.split_compose_path("compose/media/conf/app.yml"), ("media", "conf/app.yml"))

    def test_files_outside_a_stack_are_ignored(self) -> None:
        self.assertIsNone(pd.split_compose_path("inventory/group_vars/docker/compose.yml"))
        self.assertIsNone(pd.split_compose_path("compose/README.md"))
        self.assertIsNone(pd.split_compose_path("roles/compose_stacks/tasks/deploy.yml"))


class ImageKeyTest(unittest.TestCase):
    def test_strips_tag_and_digest(self) -> None:
        self.assertEqual(pd.image_key("ghcr.io/linuxserver/sonarr:4.0.16@sha256:bbbb"), "ghcr.io/linuxserver/sonarr")

    def test_keeps_registry_port(self) -> None:
        self.assertEqual(pd.image_key("registry.example.com:5000/team/app:1.0@sha256:aa"), "registry.example.com:5000/team/app")

    def test_untagged_reference(self) -> None:
        self.assertEqual(pd.image_key("docker.io/library/postgres@sha256:aa"), "docker.io/library/postgres")


class MergeUpdatesTest(unittest.TestCase):
    def test_new_stack_is_added_with_metadata(self) -> None:
        stacks = pd.merge_updates({}, {"media": ["ghcr.io/x:1@sha256:aa"]}, "abc1234", "2026-12-12 10:00 UTC")
        self.assertEqual(stacks["media"]["images"], ["ghcr.io/x:1@sha256:aa"])
        self.assertEqual(stacks["media"]["sha"], "abc1234")
        self.assertEqual(stacks["media"]["at"], "2026-12-12 10:00 UTC")

    def test_second_merge_refreshes_the_pin_instead_of_appending(self) -> None:
        first = pd.merge_updates({}, {"media": ["ghcr.io/x:1@sha256:aa"]}, "aaa", "t1")
        second = pd.merge_updates(first, {"media": ["ghcr.io/x:1@sha256:bb"]}, "bbb", "t2")
        self.assertEqual(second["media"]["images"], ["ghcr.io/x:1@sha256:bb"])
        self.assertEqual(second["media"]["sha"], "bbb")

    def test_other_images_and_stacks_are_preserved(self) -> None:
        first = pd.merge_updates({}, {"media": ["ghcr.io/x:1@sha256:aa"], "immich": ["ghcr.io/y:2@sha256:bb"]}, "aaa", "t1")
        second = pd.merge_updates(first, {"media": ["ghcr.io/z:3@sha256:cc"]}, "bbb", "t2")
        self.assertEqual(
            second["media"]["images"],
            ["ghcr.io/x:1@sha256:aa", "ghcr.io/z:3@sha256:cc"],
        )
        self.assertEqual(second["immich"]["images"], ["ghcr.io/y:2@sha256:bb"])

    def test_removal_drops_only_requested_stacks(self) -> None:
        stacks = {"media": {"images": []}, "immich": {"images": []}}
        self.assertEqual(pd.remove_stacks(stacks, ["media"]), {"immich": {"images": []}})


class IssueStateTest(unittest.TestCase):
    def test_gh_uppercase_state_is_recognized(self) -> None:
        self.assertTrue(pd.issue_is_closed({"state": "CLOSED"}))
        self.assertFalse(pd.issue_is_closed({"state": "OPEN"}))


class BodyTest(unittest.TestCase):
    def test_state_survives_a_render_parse_roundtrip(self) -> None:
        stacks = {"media": {"images": ["ghcr.io/x:1@sha256:aa"], "sha": "abc1234", "at": "now"}}
        body = pd.render_body(stacks, "https://github.com", "o/r")
        self.assertEqual(pd.parse_state(body), stacks)

    def test_rendered_table_lists_stack_images_and_deploy_line(self) -> None:
        stacks = {
            "media": {"images": ["ghcr.io/x:1@sha256:aaaa"], "sha": "abc1234", "at": "2026-12-12 10:00 UTC"},
            "immich": {"images": [], "sha": "def5678", "at": "2026-12-12 11:00 UTC"},
        }
        body = pd.render_body(stacks, "https://github.com", "o/r")
        self.assertIn("| `media` | `ghcr.io/x:1@sha256:aaaa` |", body)
        self.assertIn("_config changed_", body)
        self.assertIn("[`abc1234`](https://github.com/o/r/commit/abc1234)", body)
        self.assertIn("`/deploy immich,media`", body)

    def test_empty_list_has_no_deploy_line(self) -> None:
        body = pd.render_body({}, "https://github.com", "o/r")
        self.assertIn("Nothing is pending", body)
        self.assertNotIn("/deploy", body)
        self.assertEqual(pd.parse_state(body), {})

    def test_malformed_state_comment_is_ignored(self) -> None:
        self.assertEqual(pd.parse_state("<!-- pending-deploys {broken -->"), {})
        self.assertEqual(pd.parse_state("no marker"), {})

    def test_long_digest_is_shortened(self) -> None:
        ref = "ghcr.io/x:1@sha256:" + "a" * 64
        self.assertEqual(pd.short_ref(ref), "ghcr.io/x:1@sha256:aaaaaaaaaaaa…")


if __name__ == "__main__":
    unittest.main()
