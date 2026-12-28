"""The task states which are read from the Status line of a task block."""
import re

from smk.ledger import entries


PRERELEASE_STATUS = "DONE, PRE-RELEASE"


POSTRELEASE_STATUS = "PAUSED (POST-RELEASE)"


WAIT_STATUS = "BLOCKED: waits for "


def is_paused(block):
	"""Return True when the Status line of the task block starts with PAUSED (any case) but not with PAUSED (POST-RELEASE)."""
	return (entries.q_field(block, "Status") or "").lower().startswith("paused") and not is_postrelease(block)


def is_prerelease(block):
	"""Return True when the Status line of the task block starts with DONE, PRE-RELEASE (any case): finished, waiting for the release."""
	return (entries.q_field(block, "Status") or "").lower().startswith(PRERELEASE_STATUS.lower())


def is_postrelease(block):
	"""Return True when the Status line of the task block starts with PAUSED (POST-RELEASE) (any case): paused until the next release is completed."""
	return (entries.q_field(block, "Status") or "").lower().startswith(POSTRELEASE_STATUS.lower())


def wait_reason(block):
	"""Return "waits for Q416, T271: NOTE" when the Status line of the task block is the derived BLOCKED state of t-block, else ""."""
	m = re.match(r"BLOCKED: (waits for (?:[QT]\d+|version [0-9]|agent |date |author ).*?)(?: \(\d{4}-\d\d-\d\d\))?$", entries.q_field(block, "Status") or "")
	return m.group(1) if m else ""


def is_held(block):
	"""Return True when the open task block is PAUSED, DONE, PRE-RELEASE, PAUSED (POST-RELEASE) or BLOCKED by t-block: such a task stays in the
	open list and is skipped by the task loop, the hooks and the dashboard activity views (the one test behind all these states)."""
	return is_paused(block) or is_prerelease(block) or is_postrelease(block) or bool(wait_reason(block))
