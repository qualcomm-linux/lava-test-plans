import os
import shlex
import subprocess
import sys
from unittest.mock import patch

import pytest
from ruamel.yaml import YAML

from lava_test_plans.__main__ import main

PROJECT = "projects/meta-qcom-arduino"


def render(tmp_path, mode=None, extra_variables=""):
    variables = f"{PROJECT}/variables.yaml"
    if mode is not None or extra_variables:
        extra = tmp_path / "extra.yaml"
        extra.write_text(
            (f"SUSPEND_MODE: {mode}\n" if mode is not None else "") + extra_variables
        )
        variables += f" {extra}"
    sys.argv = shlex.split(
        f'lava_test_plans --dry-run --dry-run-path "{tmp_path}" '
        f"--variables {variables} "
        f'--testplan-device-path "lava_test_plans/{PROJECT}/devices" '
        f'--device-type ventuno-q --test-plan "meta-qcom-arduino/qcom-distro/suspend"'
    )
    assert main() == 0
    path = tmp_path / "ventuno-q" / "suspend-resume.yaml"
    return YAML(typ="safe").load(open(path))


def steps(job):
    out = []
    for action in job["actions"]:
        if "command" in action:
            out.append(action["command"]["name"])
        for d in action.get("test", {}).get("definitions", []):
            out.append(d["name"])
        for i in action.get("test", {}).get("interactive", []):
            out.append(i["name"])
    return out


def suspend_commands(job):
    return [
        s["command"]
        for action in job["actions"]
        for i in action.get("test", {}).get("interactive", [])
        for s in i["script"]
        if s["name"].endswith("-entry")
    ]


def definitions(job):
    return [
        d
        for action in job["actions"]
        for d in action.get("test", {}).get("definitions", [])
    ]


def test_default_mode(tmp_path):
    # One cycle per job, with time for the board to suspend before the
    # wake and to resume after it.
    job = render(tmp_path)
    assert steps(job) == [
        "pre-suspend-check-default",
        "suspend-button-default",
        "wait_resume",
        "wake_up",
        "wait_resume",
        "resume-button-default",
        "shell-button-default",
        "resume-check-default",
    ]
    (command,) = suspend_commands(job)
    assert "mem_sleep" not in command
    assert "echo mem > /sys/power/state" in command


def test_one_cycle_in_the_mode(tmp_path):
    job = render(tmp_path, "deep")
    (command,) = suspend_commands(job)
    assert "echo deep > /sys/power/mem_sleep" in command
    assert [d["name"] for d in definitions(job)] == [
        "pre-suspend-check-deep",
        "resume-check-deep",
    ]


@patch("lava_test_plans.__main__.resolve_git_revision", return_value=None)
def test_testkit_definitions(_resolve, tmp_path):
    # The checks come from the project's qcom-linux-testkit, told the mode.
    job = render(tmp_path, "s2idle", "TEST_DEFINITIONS_REVISION: suspend\n")
    testkit = "https://github.com/qualcomm-linux/qcom-linux-testkit/"
    suite = "Runner/suites/Kernel/Baseport"
    assert definitions(job) == [
        {
            "from": "git",
            "name": "pre-suspend-check-s2idle",
            "path": f"{suite}/Pre_Suspend_Check/Pre_Suspend_Check.yaml",
            "repository": testkit,
            "revision": "suspend",
            "lava-signal": "kmsg",
            "parameters": {"SUSPEND_MODE": "s2idle", "INHIBIT_POWER_KEY": "300"},
            "expected": ["Pre_Suspend_Check_s2idle"],
        },
        {
            "from": "git",
            "name": "resume-check-s2idle",
            "path": f"{suite}/Resume_Check/Resume_Check.yaml",
            "repository": testkit,
            "revision": "suspend",
            "lava-signal": "kmsg",
            "parameters": {"SUSPEND_MODE": "s2idle"},
            "expected": ["Resume_Check_s2idle"],
        },
    ]


@patch("lava_test_plans.__main__.resolve_git_revision", return_value=None)
def test_inhibit_power_key(_resolve, tmp_path):
    # The power key lock length can be changed, or the lock left out for
    # images without systemd-inhibit; Resume_Check never takes it.
    job = render(tmp_path, "deep", "INHIBIT_POWER_KEY: 600\n")
    pre, resume = definitions(job)
    assert pre["parameters"]["INHIBIT_POWER_KEY"] == "600"
    assert "INHIBIT_POWER_KEY" not in resume["parameters"]
    job = render(tmp_path, "deep", "INHIBIT_POWER_KEY: ''\n")
    for d in definitions(job):
        assert d["parameters"] == {"SUSPEND_MODE": "deep"}


@patch("lava_test_plans.__main__.resolve_git_revision", return_value="0123abc")
def test_testkit_archive(_resolve, tmp_path):
    # With the revision resolved, the definitions share the archive the
    # other test cases fetch.
    job = render(tmp_path)
    archive = (
        "https://github.com/qualcomm-linux/qcom-linux-testkit/archive/0123abc.tar.gz"
    )
    for d in definitions(job):
        assert d["from"] == "url"
        assert d["repository"] == archive
        assert d["strip-components"] == 1


def test_prompts(tmp_path):
    # The console echoes the command, so the markers must not match their
    # own echo; the last step hands the test shell the image's prompt.
    job = render(tmp_path)
    prompts = [
        p
        for action in job["actions"]
        for i in action.get("test", {}).get("interactive", [])
        for p in i["prompts"]
    ]
    assert prompts == [
        "PM: suspend entry",
        "lava-resumed-3",
        "root@ventuno-q",
        "root@(.*):[/~]#",
    ]
    (command,) = suspend_commands(job)
    for marker in (
        "PM: suspend entry",
        "lava-resumed-3",
        "lava-suspend-failed-3",
        "lava-suspend-unsupported-3",
    ):
        assert marker not in command


def test_failed_suspend_stops_the_job(tmp_path):
    # A mode the kernel does not offer stops the entry step; a write that
    # fails, before the suspend entry or after it (a device fails to
    # suspend), stops whichever step is waiting.
    job = render(tmp_path, "s2idle")
    scripts = [
        s
        for action in job["actions"]
        for i in action.get("test", {}).get("interactive", [])
        for s in i["script"]
        if s["name"].endswith(("-entry", "-returned"))
    ]
    failed = {
        "message": "lava-suspend-failed-3",
        "exception": "TestError",
        "error": "echo mem > /sys/power/state failed",
    }
    unsupported = {
        "message": "lava-suspend-unsupported-3",
        "exception": "TestError",
        "error": "s2idle not in /sys/power/mem_sleep",
    }
    assert [s["failures"] for s in scripts] == [[unsupported, failed], [failed]]


def test_unknown_mode_fails_generation(tmp_path, caplog):
    extra = tmp_path / "modes.yaml"
    extra.write_text("SUSPEND_MODE: mem\n")
    sys.argv = shlex.split(
        f'lava_test_plans --dry-run --dry-run-path "{tmp_path}" '
        f'--variables variables.ini "{extra}" --device-type qrb5165-rb5 '
        "--test-case suspend-resume.yaml"
    )
    assert main() == 1
    assert "SUSPEND_MODE: unknown mode 'mem'" in caplog.text
    assert not (tmp_path / "qrb5165-rb5" / "suspend-resume.yaml").exists()


def run_suspend(tmp_path, mode, mem_sleep):
    # Run the suspend command against files standing in for sysfs and procfs.
    job = render(tmp_path, mode)
    (command,) = suspend_commands(job)
    files = {
        "/sys/power/mem_sleep": mem_sleep,
        "/sys/power/state": "",
        "/proc/sys/kernel/printk": "1\t4\t1\t7\n",
    }
    for path, content in files.items():
        stand_in = tmp_path / path.replace("/", "_")
        stand_in.write_text(content)
        command = command.replace(path, str(stand_in))
    command = command.replace("sleep 5; ", "").removesuffix(" &")
    out = subprocess.run(["sh", "-c", command], capture_output=True, text=True)
    read = {p: (tmp_path / p.replace("/", "_")).read_text() for p in files}
    return out.stdout, read


def test_supported_mode_is_written(tmp_path):
    out, read = run_suspend(tmp_path, "deep", "s2idle [deep]\n")
    assert out == "lava-resumed-3\n"
    assert read["/sys/power/mem_sleep"] == "deep\n"
    assert read["/sys/power/state"] == "mem\n"
    assert read["/proc/sys/kernel/printk"] == "1\n"


def test_unsupported_mode_is_not_written(tmp_path):
    out, read = run_suspend(tmp_path, "shallow", "s2idle [deep]\n")
    assert out == "lava-suspend-unsupported-3: s2idle [deep]\n"
    assert read["/sys/power/mem_sleep"] == "s2idle [deep]\n"
    assert read["/sys/power/state"] == ""
    assert read["/proc/sys/kernel/printk"] == "1\t4\t1\t7\n"


def test_suspend_entry_reaches_the_console(tmp_path):
    # "PM: suspend entry" is an info message: the console loglevel must be
    # raised before the suspend and restored once the write returns.
    job = render(tmp_path)
    (command,) = suspend_commands(job)
    raise_level = command.index("echo 7 > /proc/sys/kernel/printk")
    suspend = command.index("echo mem > /sys/power/state")
    restore = command.index("echo $level > /proc/sys/kernel/printk")
    assert command.index("read level rest < /proc/sys/kernel/printk") < raise_level
    assert raise_level < suspend < restore < command.index("lava-resumed-")


def test_sync_before_suspend(tmp_path):
    # A long flush must end before "PM: suspend entry", or the wake can
    # come and go while the kernel still syncs after that line.
    job = render(tmp_path)
    (command,) = suspend_commands(job)
    assert command.index("sync;") < command.index("echo mem > /sys/power/state")


def test_sync_before_rtc_alarm(tmp_path):
    # On a freshly flashed board the flush can take longer than the alarm
    # is set ahead: sync first, so that the alarm cannot fire before the
    # suspend and leave nothing to wake the board.
    job = render(tmp_path, "deep", "WAKE_SOURCE: rtc\n")
    (command,) = suspend_commands(job)
    assert command.count("sync;") == 1
    assert command.index("sync;") < command.index("echo 0 > $W")


@pytest.mark.parametrize("wake", ["button", "rtc"])
def test_step_names_carry_the_wake_source(tmp_path, wake):
    # The PR summary merges the jobs of a device by test name: the button
    # and rtc jobs of a mode must not report the same step results.
    job = render(tmp_path, "deep", f"WAKE_SOURCE: {wake}\n")
    scripts = [
        s["name"]
        for action in job["actions"]
        for i in action.get("test", {}).get("interactive", [])
        for s in i["script"]
    ]
    assert scripts == [
        f"suspend-{wake}-deep-entry",
        f"resume-{wake}-deep-returned",
        f"shell-{wake}-deep-prompt",
    ]


def test_prompt_without_boot_os_prompt(tmp_path):
    # A device without a BOOT_OS_PROMPT boots on the fallback prompt; the
    # hand-back step must wait for it as well.
    extra = tmp_path / "prompt.yaml"
    extra.write_text("BOOT_OS_PROMPT: []\n")
    sys.argv = shlex.split(
        f'lava_test_plans --dry-run --dry-run-path "{tmp_path}" '
        f'--variables variables.ini "{extra}" --device-type qrb5165-rb5 '
        "--test-case suspend-resume.yaml"
    )
    assert main() == 0
    job = YAML(typ="safe").load(open(tmp_path / "qrb5165-rb5" / "suspend-resume.yaml"))
    (shell,) = [
        i
        for action in job["actions"]
        for i in action.get("test", {}).get("interactive", [])
        if i["name"].startswith("shell-")
    ]
    assert shell["prompts"] == ["root@(.*):[/~]#"]


def test_rtc_wake(tmp_path):
    # An RTC wake needs no lab command: rtc0's alarm wakes the board, so the
    # job waits longer for the resume and does not inhibit the power key.
    job = render(tmp_path, "s2idle", "WAKE_SOURCE: rtc\n")
    assert steps(job) == [
        "pre-suspend-check-s2idle",
        "suspend-rtc-s2idle",
        "resume-rtc-s2idle",
        "shell-rtc-s2idle",
        "resume-check-s2idle",
    ]
    assert job["job_name"].endswith("-suspend-resume-rtc-s2idle")
    for d in definitions(job):
        assert d["parameters"] == {"SUSPEND_MODE": "s2idle"}
    (command,) = suspend_commands(job)
    assert "echo +30 > $W" in command
    assert "lava-rtc-unavailable-3" not in command
    (entry,) = [
        s
        for action in job["actions"]
        for i in action.get("test", {}).get("interactive", [])
        for s in i["script"]
        if s["name"].endswith("-entry")
    ]
    assert {
        "message": "lava-rtc-unavailable-3",
        "exception": "TestError",
        "error": "no settable RTC wake alarm on rtc0",
    } in entry["failures"]
    resume = [
        a["test"]
        for a in job["actions"]
        if any(
            i["name"] == "resume-rtc-s2idle"
            for i in a.get("test", {}).get("interactive", [])
        )
    ]
    assert resume[0]["timeout"] == {"minutes": 3}


def test_button_wake_is_the_default(tmp_path):
    job = render(tmp_path, "s2idle")
    assert job["job_name"].endswith("-suspend-resume-button-s2idle")
    assert "wake_up" in steps(job)
    (command,) = suspend_commands(job)
    assert "wakealarm" not in command


def test_unknown_wake_source_fails_generation(tmp_path, caplog):
    extra = tmp_path / "wake.yaml"
    extra.write_text("WAKE_SOURCE: usb\n")
    sys.argv = shlex.split(
        f'lava_test_plans --dry-run --dry-run-path "{tmp_path}" '
        f'--variables variables.ini "{extra}" --device-type qrb5165-rb5 '
        "--test-case suspend-resume.yaml"
    )
    assert main() == 1
    assert "WAKE_SOURCE: unknown wake source 'usb'" in caplog.text


def run_rtc_suspend(tmp_path, alarm_writable):
    job = render(tmp_path, "deep", "WAKE_SOURCE: rtc\n")
    (command,) = suspend_commands(job)
    files = {
        "/sys/class/rtc/rtc0/wakealarm": "",
        "/sys/power/mem_sleep": "s2idle [deep]\n",
        "/sys/power/state": "",
        "/proc/sys/kernel/printk": "1\t4\t1\t7\n",
    }
    for path, content in files.items():
        stand_in = tmp_path / path.replace("/", "_")
        stand_in.write_text(content)
        command = command.replace(path, str(stand_in))
    if not alarm_writable:
        (tmp_path / "_sys_class_rtc_rtc0_wakealarm").chmod(0o444)
    command = command.replace("ls /sys/class/rtc", "echo rtc0")
    command = command.replace("sleep 5; ", "").removesuffix(" &")
    out = subprocess.run(["sh", "-c", command], capture_output=True, text=True)
    read = {p: (tmp_path / p.replace("/", "_")).read_text() for p in files}
    return out.stdout, read


def test_rtc_alarm_is_set_before_the_suspend(tmp_path):
    out, read = run_rtc_suspend(tmp_path, True)
    assert out == "lava-resumed-3\n"
    assert read["/sys/class/rtc/rtc0/wakealarm"] == "+30\n"
    assert read["/sys/power/state"] == "mem\n"


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write a read-only file")
def test_no_rtc_alarm_stops_before_the_suspend(tmp_path):
    out, read = run_rtc_suspend(tmp_path, False)
    assert out == "lava-rtc-unavailable-3: rtc0\n"
    assert read["/sys/power/state"] == ""
    assert read["/sys/power/mem_sleep"] == "s2idle [deep]\n"


CYCLE = {
    "button": [
        "pre-suspend-check-{}",
        "suspend-button-{}",
        "wait_resume",
        "wake_up",
        "wait_resume",
        "resume-button-{}",
        "shell-button-{}",
        "resume-check-{}",
    ],
    "rtc": [
        "pre-suspend-check-{}",
        "suspend-rtc-{}",
        "resume-rtc-{}",
        "shell-rtc-{}",
        "resume-check-{}",
    ],
}


@pytest.mark.parametrize("wake", ["button", "rtc"])
def test_one_cycle_per_mode(tmp_path, wake):
    # SUSPEND_MODES lists the modes per wake source: a cycle per mode, in
    # its order, each reporting results named after its mode, with time
    # for every cycle.
    job = render(
        tmp_path,
        extra_variables=(
            f"WAKE_SOURCE: {wake}\n"
            "SUSPEND_MODES:\n  button: [s2idle, deep]\n  rtc: [s2idle, deep]\n"
        ),
    )
    assert steps(job) == [s.format("s2idle") for s in CYCLE[wake]] + [
        s.format("deep") for s in CYCLE[wake]
    ]
    first, second = suspend_commands(job)
    assert "echo s2idle > /sys/power/mem_sleep" in first
    assert "echo deep > /sys/power/mem_sleep" in second
    assert [d["expected"] for d in definitions(job)] == [
        ["Pre_Suspend_Check_s2idle"],
        ["Resume_Check_s2idle"],
        ["Pre_Suspend_Check_deep"],
        ["Resume_Check_deep"],
    ]
    single = render(tmp_path, "s2idle", f"WAKE_SOURCE: {wake}\n")
    assert job["timeouts"]["job"]["minutes"] == (
        single["timeouts"]["job"]["minutes"] + 20
    )


def test_modes_follow_the_wake_source(tmp_path):
    modes = "SUSPEND_MODES:\n  button: [s2idle]\n  rtc: [deep]\n"
    job = render(tmp_path, extra_variables=modes)
    assert [d["name"] for d in definitions(job)] == [
        "pre-suspend-check-s2idle",
        "resume-check-s2idle",
    ]
    job = render(tmp_path, extra_variables="WAKE_SOURCE: rtc\n" + modes)
    assert [d["name"] for d in definitions(job)] == [
        "pre-suspend-check-deep",
        "resume-check-deep",
    ]


def test_no_modes_for_the_wake_source_tests_default(tmp_path):
    job = render(
        tmp_path, extra_variables="WAKE_SOURCE: rtc\nSUSPEND_MODES:\n  button: [deep]\n"
    )
    assert [d["name"] for d in definitions(job)] == [
        "pre-suspend-check-default",
        "resume-check-default",
    ]


def test_suspend_mode_overrides_the_list(tmp_path):
    job = render(tmp_path, "deep", "SUSPEND_MODES:\n  button: [s2idle, shallow]\n")
    assert [d["name"] for d in definitions(job)] == [
        "pre-suspend-check-deep",
        "resume-check-deep",
    ]


def render_fails(tmp_path, caplog, variables):
    extra = tmp_path / "modes.yaml"
    extra.write_text(variables)
    sys.argv = shlex.split(
        f'lava_test_plans --dry-run --dry-run-path "{tmp_path}" '
        f'--variables variables.ini "{extra}" --device-type qrb5165-rb5 '
        "--test-case suspend-resume.yaml"
    )
    assert main() == 1
    assert not (tmp_path / "qrb5165-rb5" / "suspend-resume.yaml").exists()
    return caplog.text


def test_unknown_mode_in_the_list_fails_generation(tmp_path, caplog):
    log = render_fails(tmp_path, caplog, "SUSPEND_MODES:\n  button: [s2idle, mem]\n")
    assert "SUSPEND_MODES: unknown mode 'mem' for 'button'" in log


def test_repeated_mode_fails_generation(tmp_path, caplog):
    log = render_fails(tmp_path, caplog, "SUSPEND_MODES:\n  button: [deep, deep]\n")
    assert "SUSPEND_MODES: mode 'deep' is listed more than once for 'button'" in log


@pytest.mark.parametrize(
    "variables,message",
    [
        (
            "SUSPEND_MODES:\n  buton: [deep]\n",
            "SUSPEND_MODES: unknown wake source 'buton'",
        ),
        ("SUSPEND_MODES:\n  rtc: []\n", "expected a list of modes for 'rtc'"),
        ("SUSPEND_MODES:\n  rtc:\n", "expected a list of modes for 'rtc'"),
        (
            "SUSPEND_MODES:\n",
            "SUSPEND_MODES: expected a mapping of wake source to modes",
        ),
        # The other wake source's list is checked too.
        (
            "SUSPEND_MODES:\n  button: [s2idle]\n  rtc: [dep]\n",
            "SUSPEND_MODES: unknown mode 'dep' for 'rtc'",
        ),
    ],
)
def test_invalid_suspend_modes_fail_generation(tmp_path, caplog, variables, message):
    assert message in render_fails(tmp_path, caplog, variables)


@pytest.mark.parametrize(
    "variables,message",
    [
        ("SUSPEND_MODES: [s2idle, deep]\n", "expected a mapping of wake source"),
        ("SUSPEND_MODES:\n  buton: [deep]\n", "unknown wake source 'buton'"),
        ("SUSPEND_MODES:\n  button: deep\n", "expected a list of modes for 'button'"),
        (
            "SUSPEND_MODES:\n  button: [s2idle]\n  rtc: [dep]\n",
            "unknown mode 'dep' for 'rtc'",
        ),
    ],
)
def test_pre_merge_job_with_invalid_suspend_modes_fails(
    tmp_path, caplog, variables, message
):
    # A typo in SUSPEND_MODES must stop the generation, not skip the
    # pre-merge job: the wrapper renders the test case, which rejects it.
    extra = tmp_path / "modes.yaml"
    extra.write_text(variables)
    sys.argv = shlex.split(
        f'lava_test_plans --dry-run --dry-run-path "{tmp_path}" '
        f'--variables variables.ini "{extra}" --device-type qrb5165-rb5 '
        "--test-case pre-merge-suspend-button-deep.yaml"
    )
    assert main() == 1
    assert message in caplog.text
    assert not (
        tmp_path / "qrb5165-rb5" / "pre-merge-suspend-button-deep.yaml"
    ).exists()


def test_pre_merge_job_without_the_mode_is_skipped(tmp_path, caplog):
    # A valid SUSPEND_MODES without the job's mode renders nothing.
    extra = tmp_path / "modes.yaml"
    extra.write_text("SUSPEND_MODES:\n  button: [s2idle]\n  rtc: [deep]\n")
    sys.argv = shlex.split(
        f'lava_test_plans --dry-run --dry-run-path "{tmp_path}" '
        f'--variables variables.ini "{extra}" --device-type qrb5165-rb5 '
        "--test-case pre-merge-suspend-button-deep.yaml"
    )
    assert main() == 0
    assert not (
        tmp_path / "qrb5165-rb5" / "pre-merge-suspend-button-deep.yaml"
    ).exists()


def test_mode_string_instead_of_list_fails_generation(tmp_path, caplog):
    log = render_fails(tmp_path, caplog, "SUSPEND_MODES:\n  button: s2idle\n")
    assert "SUSPEND_MODES: expected a list of modes for 'button'" in log


def test_list_instead_of_mapping_fails_generation(tmp_path, caplog):
    log = render_fails(tmp_path, caplog, "SUSPEND_MODES: [s2idle]\n")
    assert "SUSPEND_MODES: expected a mapping of wake source to modes" in log


# Modes the suspend-resume test case covers on each target, per project and
# wake source, from the linux-qcom 6.18 results in qcom-linux-testkit #629.
# Targets that are not listed test the kernel's default mode.
LEMANS = {"button": ["s2idle"], "rtc": ["s2idle"]}
QCS9100 = {"button": ["s2idle", "deep"], "rtc": ["s2idle", "deep"]}
HAMOA = {"button": ["s2idle", "deep"]}
PURWA = {"button": ["s2idle"]}
MONACO_EVK = {"rtc": ["deep"]}
RB3GEN2 = {"button": ["s2idle", "deep"], "rtc": ["deep"]}
RB1 = {"button": ["s2idle"], "rtc": ["s2idle"]}
SHIKRA = {"button": ["s2idle", "deep"], "rtc": ["s2idle", "deep"]}
suspend_modes_per_device = {
    "meta-qcom": {
        "iq-9075-evk": LEMANS,
        "qcs9100-ride": QCS9100,
        "qcs9100-ride-sx": QCS9100,
        "iq-x7181-evk": HAMOA,
        "iq-x5121-evk": PURWA,
        "purwa-iot-evk": PURWA,
        "iq-8275-evk": MONACO_EVK,
        "rb3gen2-core-kit": RB3GEN2,
        "rb1-core-kit": RB1,
        "shikra-evk": SHIKRA,
    },
    "qcom-deb-images": {
        "lemans-evk": LEMANS,
        "qcs9100-ride-r3": QCS9100,
        "hamoa-iot-evk": HAMOA,
        "purwa-iot-evk": PURWA,
        "monaco-evk": MONACO_EVK,
        "qcs6490-rb3gen2": RB3GEN2,
        "qrb2210-rb1": RB1,
        "shikra-iqs-evk": SHIKRA,
    },
}


@pytest.mark.parametrize(
    "project,device_name,wake,expected_modes",
    [
        (project, device_name, wake, modes.get(wake, ["default"]))
        for project, devices in sorted(suspend_modes_per_device.items())
        for device_name, modes in sorted(devices.items())
        for wake in ("button", "rtc")
    ],
)
def test_suspend_modes_per_device(project, device_name, wake, expected_modes, tmp_path):
    device = f"projects/{project}/devices/{device_name}"
    extra = tmp_path / "wake.yaml"
    extra.write_text(f"WAKE_SOURCE: {wake}\n")
    sys.argv = shlex.split(
        f'lava_test_plans --dry-run --dry-run-path "{tmp_path}" '
        f'--variables "variables.ini" "{extra}" '
        f'--testplan-device-path "lava_test_plans/projects/{project}/devices" '
        f'--device-type "{device}" --test-case suspend-resume.yaml'
    )
    assert main() == 0
    job = YAML(typ="safe").load(open(tmp_path / device / "suspend-resume.yaml"))
    assert [d["name"] for d in definitions(job)] == [
        f"{check}-{mode}"
        for mode in expected_modes
        for check in ("pre-suspend-check", "resume-check")
    ]


@pytest.mark.parametrize(
    "project,plan,device_name,jobs",
    [
        (
            "meta-qcom",
            "meta-qcom/qcom-distro/pre-merge",
            "qcs9100-ride",
            {"button-s2idle", "button-deep", "rtc-s2idle", "rtc-deep"},
        ),
        (
            "meta-qcom",
            "meta-qcom/qcom-distro/pre-merge",
            "iq-x7181-evk",
            {"button-s2idle", "button-deep"},
        ),
        ("meta-qcom", "meta-qcom/qcom-distro/pre-merge", "iq-8275-evk", {"rtc-deep"}),
        ("meta-qcom", "meta-qcom/qcom-distro/pre-merge", "monaco-ride", set()),
        (
            "qcom-deb-images",
            "qcom-deb-images/debian/pre-merge",
            "qcs6490-rb3gen2",
            {"button-s2idle", "button-deep", "rtc-deep"},
        ),
        ("qcom-deb-images", "qcom-deb-images/debian/pre-merge", "qcs8300-ride", set()),
    ],
)
def test_pre_merge_jobs_per_wake_source_and_mode(
    project, plan, device_name, jobs, tmp_path
):
    # The pre-merge plans get a single-cycle suspend job per wake source and
    # mode the device lists, and none for the others.
    sys.argv = shlex.split(
        f'lava_test_plans --dry-run --dry-run-path "{tmp_path}" '
        f'--variables "variables.ini" '
        f'--testplan-device-path "lava_test_plans/projects/{project}/devices" '
        f'--device-type "{device_name}" --test-plan "{plan}"'
    )
    assert main() == 0
    rendered = {
        f"{wake}-{mode}"
        for wake in ("button", "rtc")
        for mode in ("s2idle", "deep")
        if (tmp_path / device_name / f"pre-merge-suspend-{wake}-{mode}.yaml").exists()
    }
    assert rendered == jobs
    for name in rendered:
        wake, mode = name.split("-")
        job = YAML(typ="safe").load(
            open(tmp_path / device_name / f"pre-merge-suspend-{name}.yaml")
        )
        assert job["job_name"].endswith(f"-suspend-resume-{wake}-{mode}")
        assert ("wake_up" in steps(job)) == (wake == "button")
        assert [d["name"] for d in definitions(job)] == [
            f"pre-suspend-check-{mode}",
            f"resume-check-{mode}",
        ]
