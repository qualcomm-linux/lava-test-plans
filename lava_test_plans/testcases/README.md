# Test cases

Each file in this directory renders one LAVA job. Files whose name is not
`boot.yaml` or `u-boot.yaml` group test definitions from
[qcom-linux-testkit](https://github.com/qualcomm-linux/qcom-linux-testkit) by
functional area, so that one area maps to one LAVA job and one result suite per
test definition.

The paths in `all_tests` refer to test definitions as they are laid out from tag
`testkit-2026.08.30` onwards. Set `TEST_DEFINITIONS_REPOSITORY` (and optionally
`TEST_DEFINITIONS_REVISION`) in the project variables to pin the revision that
is fetched.

## Areas

| Test case | qcom-linux-testkit suites |
| --- | --- |
| `kernel-baseport.yaml` | `Kernel/Baseport` core (CPU, IRQ, timers, buses, IOMMU), `Kernel/DCVS`, `Kernel/Scheduler` |
| `kernel-remoteproc.yaml` | `Kernel/Baseport` remoteproc family and SMP2P |
| `kernel-interconnect.yaml` | `Kernel/Baseport` interconnect, LLCC, BWMON, MEMLAT, EDAC, DMAEngine |
| `kernel-peripherals.yaml` | `Kernel/Baseport` PCIe, USB host, IPA, RMNET |
| `kernel-storage.yaml` | `Kernel/Baseport/Storage` |
| `kernel-security.yaml` | `Kernel/Baseport` crypto, RNG, fscrypt and the MinkIPC/QTEE stack |
| `kernel-coresight.yaml` | `Kernel/DEBUG` plus the STM/ETM baseport tests |
| `kernel-rt.yaml` | `Kernel/RT-tests` |
| `connectivity-bluetooth.yaml` | `Connectivity/Bluetooth` |
| `connectivity-ethernet.yaml` | `Connectivity/Ethernet` |
| `connectivity-wifi.yaml` | `Connectivity/WiFi` |
| `multimedia-audio.yaml` | `Multimedia/Audio`, the ten playback and ten record configurations |
| `multimedia-audio-minimal.yaml` | `Multimedia/Audio` ALSA-only variants, for minimal images |
| `multimedia-camera.yaml` | `Multimedia/Camera` |
| `multimedia-display.yaml` | `Multimedia/Display` |
| `multimedia-graphics.yaml` | `Multimedia/Graphics`, Wayland clients |
| `multimedia-graphics-x11.yaml` | `Multimedia/Graphics`, X11 clients |
| `multimedia-gstreamer.yaml` | `Multimedia/GSTreamer` |
| `multimedia-video.yaml` | `Multimedia/Video` |
| `multimedia-dsp.yaml` | `Multimedia/CDSP`, `Multimedia/DSP_AudioPD`, `Multimedia/OpenCV`, `Multimedia/Sensors` |
| `performance.yaml` | `Performance`, except Geekbench |
| `performance-geekbench.yaml` | `Performance/Geekbench` |
| `system.yaml` | `System` |
| `virtualization.yaml` | `Virtualization` |

The `pre-merge-*.yaml` test cases stay as they are. They deliberately pick a
small subset across several areas so that a pull request gets a fast answer.

`Kernel/Baseport/Kernel_Selftests`, `Kernel/Baseport/Reboot_health_check`,
`Kernel/Stress/Stressapptest` and `Kernel/Stress/Stress-ng` are not covered:
qcom-linux-testkit ships a `run.sh` but no LAVA test definition for them, so
there is nothing for `path:` to point at.

## Suspend and resume

`suspend-resume.yaml` suspends the board to RAM and wakes it, once per mode
the board is tested in. The modes are `default` (the kernel's
`/sys/power/mem_sleep` setting), `s2idle`, `shallow` and `deep`; other
values fail the job generation. A device lists its modes per wake source
in `TESTCASE_VARIABLES`, the way it lists its FastRPC domains:

```
{% set TESTCASE_VARIABLES = {
    "SUSPEND_MODES": {"button": ['s2idle', 'deep'], "rtc": ['deep']}
} %}
```

The cycles for the job's `WAKE_SOURCE` run in that order in one job, each
with results named after its mode (`Pre_Suspend_Check_s2idle`,
`Resume_Check_s2idle`, ...). List only modes the board completes a cycle
in: a mode that resets or hangs the board ends the job there. A device
without modes for the wake source tests `default`; `SUSPEND_MODE` set in
the variables tests that one mode instead. `Pre_Suspend_Check` and `Resume_Check` from
qcom-linux-testkit (`TEST_DEFINITIONS_REPOSITORY`) run before and after the
cycle: they tell a resume from a reboot and check the suspend statistics and
the kernel log of the cycle.

The suspend is started in the background, with the console loglevel raised
so that the kernel's `PM: suspend entry` reaches the console; it works on
any image with a POSIX shell whose kernel console is the connection LAVA
reads. A suspend that does not start within a minute fails the
`suspend-<mode>-entry` case with a timeout; a mode missing from
`/sys/power/mem_sleep`, like a write to `/sys/power/state` that fails, ends
the job with a `TestError`. After the entry, `wait_resume` gives the board
time to finish suspending, `wake_up` wakes it and `wait_resume` gives it
time to resume. The job then waits for the marker the background job
prints after the resume, and for the shell prompt the boot accepts
(`BOOT_OS_PROMPT` or `root@(.*):[/~]#`), before `Resume_Check`.

The device dictionary must provide both user commands: `wake_up`, which
wakes the board (a power button press or an equivalent lab signal), and
`wait_resume`, a delay. Devices without them exclude the test plan with
`EXCLUDED_TESTPLANS`. That is the default wake, `WAKE_SOURCE: button`.

With `WAKE_SOURCE: rtc` the board's RTC wakes it instead, and no user
command is needed: right before the suspend the job clears rtc0's wake
alarm and sets it `RTC_WAKE_SECONDS` (default 30) seconds ahead, then
waits for the resume marker. A board without a settable alarm on rtc0 ends
the job with a `TestError` (`lava-rtc-unavailable-3`) before the suspend.
The job name ends in the wake source (`suspend-resume-button`,
`suspend-resume-rtc`).

systemd-logind powers the board off on a power button press by default, so
for a button wake `Pre_Suspend_Check` takes a `systemd-inhibit` lock on the
power key for `INHIBIT_POWER_KEY` seconds (default 300, enough for the whole
cycle; an RTC wake leaves it out unless `INHIBIT_POWER_KEY` is set).
Set it to an empty string for images without `systemd-inhibit`, where the
lock would fail the `power-key-inhibited` check.

The meta-qcom and qcom-deb-images pre-merge plans run it as one job per
wake source and mode, each with a single cycle:
`pre-merge-suspend-button-s2idle.yaml`, `pre-merge-suspend-button-deep.yaml`,
`pre-merge-suspend-rtc-s2idle.yaml` and `pre-merge-suspend-rtc-deep.yaml`.
A failed cycle can leave the board unable to suspend again, so a mode
tested after it in the same job would not get a fair result. Only a device
that lists the mode in `SUSPEND_MODES` for the wake source gets that job:
for the others the test case renders nothing, and lava_test_plans skips it.
So a board joins the suspend testing by listing its modes, with no
`EXCLUDED_TESTPLANS` entries needed elsewhere.
A `SUSPEND_MODES` that is not a mapping of `button`/`rtc` to lists of
known modes stops the generation of these jobs, as it does for
`suspend-resume.yaml`, instead of leaving the device untested.

## Tests that need lab setup

Some entries carry an `include` condition and only end up in the job when the
matching variable is set, because they need something the board cannot provide
on its own:

| Variable | Enables |
| --- | --- |
| `AUDIO_CLIPS_URL` | audio playback (the clip bundle is deployed as a rootfs overlay) |
| `WIFI_SSID_NAME`, `WIFI_SSID_PASSWORD` | `WiFi_Dynamic_IP`, `WiFi_Manual_IP` |
| `BT_TARGET_MAC` | `BT_SCAN_PAIR` |
| `ETH_IPERF_SERVER` | `Ethernet_Throughput_Validation` |
| `ETH_DUAL_INTERFACES` | `Ethernet_Dual_Port_Validation` |
| `ETH_SUSPEND_ENABLE` | `Ethernet_Suspend_Resume_Validation` |
| `NHX_JSON` | `Camera_NHX` |

## Skipping tests per device

A device file under `projects/<project>/devices/` can drop individual tests with
`EXCLUDED_TESTS` (matched against the `name` of an entry in `all_tests`) and
whole test cases with `EXCLUDED_TESTPLANS`.
