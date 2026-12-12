# check_homeassistant

A Nagios/Icinga plugin for [Home Assistant](https://www.home-assistant.io/),
written in Python 3 with the standard library only. It talks to the Home
Assistant REST API, so the monitoring host needs nothing but network access
and an access token.

Checking that the web interface answers shows that Home Assistant is up, not
that it works. This plugin looks at what usually breaks unnoticed: updates that
wait for weeks, integrations that failed to load, devices that dropped off, and
empty batteries.

| Mode | Answers |
|---|---|
| `health` | Does Home Assistant answer, is it running (not in safe or recovery mode), and how fast? |
| `updates` | Which updates are pending: Home Assistant Core, OS, Supervisor, add-ons, device firmware, custom integrations? |
| `unavailable` | How many entities are unavailable? |
| `battery` | Which batteries are low? |
| `integrations` | Is every integration (config entry) loaded? |
| `entity` | What is the value, state or age of one entity? Thresholds, expected states, regular expressions. |
| `psi` | How much does the Home Assistant host wait for CPU, I/O and memory (pressure stall information)? |

## Usage

```sh
check_homeassistant health       -H ha.example.com -f /etc/icinga2/ha.token
check_homeassistant updates      -H ha.example.com -f /etc/icinga2/ha.token
check_homeassistant unavailable  -H ha.example.com -f /etc/icinga2/ha.token -w 20 -c 50 -x 'sensor.guest_*'
check_homeassistant battery      -H ha.example.com -f /etc/icinga2/ha.token
check_homeassistant integrations -H ha.example.com -f /etc/icinga2/ha.token
check_homeassistant entity       -H ha.example.com -f /etc/icinga2/ha.token -e sensor.system_monitor_disk_free -w 5: -c 2:
check_homeassistant psi          -H ha.example.com -f /etc/icinga2/ha.token
```

```
HOMEASSISTANT HEALTH OK - version 2026.11.2, RUNNING, 201 components, answered in 0.023s | time=0.023s;;;0 components=201;;;0
HOMEASSISTANT UPDATES WARNING - 3 of 21 updates available: Home Assistant Core Update 2026.11.2 -> 2026.11.3, Attic Firmware 2026.11.0 -> 2026.11.1, ... | pending=3;;;0;21 entities=21;;;0
HOMEASSISTANT BATTERY OK - 3 batteries ok, lowest 36% | sensor.phone_battery_level=91%;20;10;0;100 ...
HOMEASSISTANT INTEGRATIONS WARNING - 1 of 31 integrations not loaded: dlna_dms (Media server): not_loaded
```

Common options: `-H` host name (required), `-p` port (default 8123), `-S` for
HTTPS, `-k` to skip certificate verification, `-t` timeout in seconds, `-f`
token file, `-w` and `-c` thresholds, `-x` exclude, `-v` list more entities.

## Access token

Create a long-lived access token in Home Assistant under **your profile →
Security → Long-lived access tokens** and put it into a file that only the
monitoring user can read:

```sh
install -m 0600 -o nagios /dev/null /etc/nagios/ha.token
cat > /etc/nagios/ha.token      # paste the token, then Ctrl-D
```

Use the file with `-f`, or set `HOMEASSISTANT_TOKEN_FILE`. The plugin has no
option for the token itself, because a token on the command line is visible to
every user in the process list and ends up in the monitoring configuration.
`HOMEASSISTANT_TOKEN` is read as a last resort.

The token of a normal user should be enough for all modes except
`integrations`, which needs an administrator, because the list of config
entries is an admin endpoint of the API. Without it that mode ends UNKNOWN.

## Modes

### health

CRITICAL if the API does not answer "API running." or Home Assistant reports a
state other than `RUNNING`. WARNING in safe mode or recovery mode. `-w` and `-c`
are limits for the response time in seconds.

### updates

Reads every `update.*` entity and reports those that are `on`. Home Assistant
turns an update `off` when you have skipped that version, so skipped updates do
not count. Without thresholds any pending update is a WARNING; with `-w 3 -c 10`
it takes that many. `-x` skips entities by id or name, for example
`-x 'update.*_firmware'` if you update devices only now and then.

### unavailable

Counts entities in state `unavailable`, which means a device or integration
does not answer. `--unknown` counts state `unknown` too. Without `-w` and `-c`
it only reports, so first look at the number on your system and then set
thresholds a little above it. One flaky integration often accounts for most of
the entities. Exclude it with `-x`, for example `-x 'binary_sensor.stiebel_*'`
or by friendly name, and check it with `integrations` instead.

### battery

Looks at entities with device class `battery`: sensors with a level in percent,
and binary sensors, where `on` means the battery is low. The defaults are
WARNING below 20 % and CRITICAL below 10 %. Use `-w` and `-c` as ranges of
the percentage: `-w 30: -c 15:` alerts below 30 and below 15. Unavailable
batteries are counted in the output, not treated as empty. The levels are in
the performance data (up to 20, lowest first).

### integrations

Lists the config entries that are not `loaded`. `setup_error`, `migration_error`
and `failed_unload` are CRITICAL; `setup_retry`, `not_loaded` and
`setup_in_progress` are WARNING. Entries you have disabled in Home Assistant are
ignored. `-x` matches the domain or the title of the entry.

### psi

Reads the pressure stall information that the System Monitor integration
provides (the share of time tasks wait for CPU, I/O or memory) and reports it
like the PSI check of the [NETWAYS plugins](https://github.com/NETWAYS/check_system_basics)
does on other hosts: the same performance data labels
(`memory-some-avg10`, `memory-full-total`, ...) and the same thresholds, so the
graphs of a Home Assistant host look like those of every other host.

Enable the entities first (Settings > Devices & services > System Monitor:
the *CPU/IO/Memory pressure ... average* and *... total* sensors are disabled by
default). The CPU has no "full" pressure.

Defaults (ranges as in the plugin guidelines, `@a:b` means "warn inside"):
CPU and I/O warn at `@30:100`, critical at `@95:100`; memory warn at `@10:100`,
critical at `@25:100`; the memory "full" 60 s average warns at `@5:100`,
critical at `@10:100`. Override them with `--warning-<cpu|io|memory>-avg`,
`--critical-<cpu|io|memory>-avg` and `--warning-<io|memory>-full-avg60`,
`--critical-<io|memory>-full-avg60`.

```
HOMEASSISTANT PSI OK - states: ok=5 (cpu some 0/0/0; io some 0/0/0.01; io full 0/0/0; memory some 0/0/0; memory full 0/0/0, avg10/60/300 in %) | cpu-some-avg10=0%;@30:100;@95:100;0;100 ... memory-full-total=131953417c;;;0
```

### entity

Checks one entity (`-e sensor.system_monitor_disk_free`).

- A **number** is compared with `-w` and `-c`, and goes into the performance
  data with its unit if that is `%`, `s` or `B`.
- A **text state** is compared with `--expect` (CRITICAL unless the state is
  one of the given texts) and `--not-expect` (CRITICAL if it is). Both can be
  given several times. With `-R` they are regular expressions that must match
  the whole state: `-R --expect 'on|idle'`.
- A **timestamp** (`--timestamp`) is an entity whose state is a date and time,
  as epoch seconds or ISO 8601, for example a "last seen" sensor. `-w` and `-c`
  are ranges of its age in seconds, so `--timestamp -w 60 -c 300` alerts when
  the entity was set more than a minute or five minutes ago. A time without
  a zone is read as local time. The age is in the performance data.
- A **clock** (`--clock`) is an entity whose state is the clock of a device,
  for example the real-time clock of an inverter. The plugin compares it with
  the time Home Assistant stored the reading (`last_reported`, or
  `last_updated`), so the polling interval does not count. `-w` and `-c` are
  ranges of the size of the offset in seconds, in either direction:
  `--clock -w 60 -c 300` alerts when the clock is more than a minute or five
  minutes fast or slow. The performance data holds the signed offset,
  positive when the device clock is fast. A
  time without a zone is read as local time of the monitoring host. The
  reading's age is shown in the output; if the device stops reporting, its
  entity usually turns unavailable.

An unavailable or unknown entity is a WARNING, or CRITICAL with
`--unavailable-critical`. An entity that does not exist is UNKNOWN.

#### Moving from check_hassio

`entity` does what the `check_hassio` plugin of the same job does. The options
map like this:

| check_hassio | check_homeassistant entity |
|---|---|
| `-s sensor.x` | `-e sensor.x` |
| `-t TOKEN` | `-f TOKENFILE` (the token never goes on the command line) |
| `-P 8123` | `-p 8123` |
| `-I`, `-F` | nothing, numbers are recognised |
| `-w W -c C` (above) | `-w W -c C` |
| `-W W -C C` (below) | `-w W: -c C:` |
| `-r A:B` | `-c A:B` (CRITICAL outside the range) |
| `-e TEXT` | `--expect TEXT` |
| `-n TEXT` | `--not-expect TEXT` |
| `-R` | `-R` (matches the whole state, not only the beginning) |
| `-T -e SECONDS` | `--timestamp -c SECONDS` |

Differences: thresholds are ranges, so `-w` and `-c` may be given alone; the
numbers go into the performance data; and unavailable entities are reported as
such instead of failing.

## Thresholds

Thresholds are ranges as defined by the monitoring plugin guidelines: `10`
alerts outside 0..10, `10:` below 10, `'~:10'` above 10, `10:20` outside 10..20,
and `@10:20` inside 10..20. Quote a range with `~`, because bash expands an
unquoted `~:10` to your home directory followed by `:10`. In the performance
data, ranges with only one bound are written as that plain number, as graphing
tools expect.

## Naemon / Nagios / OMD

```
define command {
  command_name  check_homeassistant
  command_line  /usr/lib/nagios/plugins/check_homeassistant $ARG1$ -H $HOSTADDRESS$ -f /etc/nagios/ha.token $ARG2$
}

define service {
  use                  generic-service
  host_name            homeassistant
  service_description  Home Assistant updates
  check_command        check_homeassistant!updates!
  check_interval       360
}
define service {
  use                  generic-service
  host_name            homeassistant
  service_description  Home Assistant integrations
  check_command        check_homeassistant!integrations!
}
define service {
  use                  generic-service
  host_name            homeassistant
  service_description  Home Assistant disk free
  check_command        check_homeassistant!entity!-e sensor.system_monitor_disk_free -w 5: -c 2:
}
```

`-e sensor.system_monitor_disk_free` and similar entities come from the System
Monitor integration; any numeric entity works the same way.

## Exit codes

`0` OK, `1` WARNING, `2` CRITICAL, `3` UNKNOWN. An unreachable server is
CRITICAL; a rejected token, a missing token or an unparsable answer is UNKNOWN.
So is a wrong command line, which argparse alone would report with exit code 2,
i.e. CRITICAL.

## Bash completion

`completions/check_homeassistant` completes the modes, the options of each mode
and their values, also when the plugin is called by its full path. Copy it to
bash-completion's directory:

```sh
install -D -m 0644 completions/check_homeassistant /usr/share/bash-completion/completions/check_homeassistant
```

## Tests

```sh
python3 -m unittest -v
```

The tests start a mock Home Assistant on localhost, so no real instance is
needed.

## License

GPL-2.0-or-later, see [LICENSE](LICENSE).
