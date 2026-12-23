# Changelog

## 2026.12.0

Dear parents, and everyone who watches over a sleeping child with a Philips Avent baby monitor 🎄

This is my Christmas present for you 🎁 It's the biggest release this project has had: twenty-four pull requests, and most of them were not written by me. Your monitor can now stream over your own network on protocol 3.3 and 3.4 too, not only 3.5, and asks for 1080p, without the Tuya cloud in the middle. The picture plays on iPhones and in Safari, Home Assistant's own player has sound, you can upload your own lullabies, and you can see how long the lullaby and the night light have left. I hope you like it, and that it lets you check on your little ones a bit more calmly at night 👶

When I started this in April, I only wanted to see one monitor in Home Assistant. Since then 43 people have written code, tested release candidates, sent logs taken at night while their children slept in the next room, and opened issues on models I have never held in my hands. I could not have done this alone, and I've tried to name all of you at the bottom of this page ❤️

Merry Christmas to you and your families ✨ If something breaks while you unwrap it, please open an issue. I'll read it, maybe a little more slowly between the 24th and the 26th.

Andrea

### Before you update

Update the integration and this card together. Several new options need both: an older bridge ignores them, and with **Password on the RTSP streams** on, an older bridge serves without a password and the integration opens a repair issue to say so. Every new option is off, or keeps the old behaviour, until you change it.

**The detection switches are now configuration entities.** "Motion alert", "Sound alert" and "Cry alert" are now called "Detect motion", "Detect sound" and "Detect crying", under Configuration on the device page. Their entity ids do not change (Luuk Visser, [#154](https://github.com/thekoma/aventproxy/pull/154)). Home Assistant leaves configuration entities out when an action targets a whole area or device, and Assist no longer exposes them by default. An automation that turns them on with `switch.turn_on` on an area or on the monitor device stops reaching them, with no error. Target them by entity id instead.

**Not tried on a real monitor yet:** commands over the held LAN session on a protocol 3.5 monitor ([#195](https://github.com/thekoma/aventproxy/pull/195)), **Two-way audio over the LAN**, and the lullaby fix for reversed track ids ([#190](https://github.com/thekoma/aventproxy/pull/190)). If you have one of those, a line on [#110](https://github.com/thekoma/aventproxy/issues/110) with your model and firmware would help a lot.

### Integration

- New sensors **Lullaby time left** and **Night light time left** count down the monitor's timer, with an `ends_at` attribute. A pause keeps the end (Luuk Visser, [#139](https://github.com/thekoma/aventproxy/pull/139)).
- Upload your own audio into the monitor's two custom lullaby slots with the `upload_lullaby` action (up to 90 seconds), remove it with `delete_lullaby`, and play it from the new **Lullaby recording** select. The select is unavailable while the monitor holds no recording (David Haasnoot, [#134](https://github.com/thekoma/aventproxy/pull/134)).
- **Motion sensitivity** and **Sound sensitivity** selects, once the monitor reports them: low, medium and high, or low and high on the SCD860, as its app has them (Luuk Visser, [#202](https://github.com/thekoma/aventproxy/pull/202); [#218](https://github.com/thekoma/aventproxy/pull/218)).
- **Temperature alert** switch and its lower and upper limits, 0 to 40 °C. The alarm itself is a Tuya cloud message, not an entity (Luuk Visser, [#203](https://github.com/thekoma/aventproxy/pull/203)).
- **Snapshot interval** under Configure: a dashboard picture is pulled at most once per interval, so it no longer wakes the monitor's stream on every refresh. 0 turns it off (Luuk Visser, [#180](https://github.com/thekoma/aventproxy/pull/180)).
- The LAN keep-alive fails fast: a monitor that went silent is noticed in about 5 to 14 seconds instead of 15 to 60 (Luuk Visser, [#145](https://github.com/thekoma/aventproxy/pull/145)).
- A SenseIQ sleep session no longer drops out during a sleep stage longer than 5 minutes (Matyas Kone, [#207](https://github.com/thekoma/aventproxy/pull/207)).
- The device page shows the model name for three more product ids (Luuk Visser, [#201](https://github.com/thekoma/aventproxy/pull/201)).
- On protocol 3.4 and 3.5, commands use the held LAN session, and fall back after 3 seconds ([#195](https://github.com/thekoma/aventproxy/pull/195)). The LAN listener restarts after an unexpected error (Luuk Visser, [#179](https://github.com/thekoma/aventproxy/pull/179)).
- Lullaby picks work on monitors whose track ids are reversed, such as product 7d9t… ([#190](https://github.com/thekoma/aventproxy/pull/190), [#189](https://github.com/thekoma/aventproxy/issues/189)).
- The SCD860's sound pushes now fire **Sound detected**. FallenRiteMonk confirmed it on the rc ([#191](https://github.com/thekoma/aventproxy/pull/191), [#59](https://github.com/thekoma/aventproxy/issues/59)).
- An HTML error page from the cloud while fetching the lullaby list no longer fails the whole poll.

### Integration and add-on (update both)

- **Stream path**, a diagnostic sensor that is off by default, shows how each stream runs: `local`, `imm`, `webrtc` or `idle`. The bridge serves it on the RTSP port + 1. Turning it on restarts the bridge once (Luuk Visser, [#182](https://github.com/thekoma/aventproxy/pull/182)).
- **Cloud fallback** under Configure picks what a stream uses when it does not take the LAN: `webrtc` (the default, as before), `webrtc_lan`, which drops the STUN/TURN servers ([#183](https://github.com/thekoma/aventproxy/pull/183)), or `none`, which keeps the bridge off the cloud for streaming entirely ([#185](https://github.com/thekoma/aventproxy/pull/185)). The form refuses `none` with two-way audio on or LAN streaming off (Luuk Visser).
- **Password on the RTSP streams** (off): RTSP Digest on every stream, and a token on the status port. While it is off and the bridge listens beyond localhost, the add-on log says so at start (Luuk Visser, [#186](https://github.com/thekoma/aventproxy/pull/186)).
- **Sound in Home Assistant's own player**: a stream asked for with `?audio=aac` carries an AAC copy of the audio, which HLS can play. The image now ships a small static ffmpeg (about 3 MB) for it (Luuk Visser, [#188](https://github.com/thekoma/aventproxy/pull/188)).
- **Two-way audio over the LAN** (off): a talk uses the stream's own LAN or imm session, the way the Philips app talks, instead of opening a cloud session for each talk. Needs **Two-way audio (talkback)** on (Luuk Visser, [#204](https://github.com/thekoma/aventproxy/pull/204)).

### Add-on

- LAN streaming for monitors on protocol 3.4 and 3.3, about 0.4 seconds faster to start, asking for 1080p (Luuk Visser, [#155](https://github.com/thekoma/aventproxy/pull/155), [#156](https://github.com/thekoma/aventproxy/pull/156), [#157](https://github.com/thekoma/aventproxy/pull/157), [#158](https://github.com/thekoma/aventproxy/pull/158)). ngandhy saw 1920x1080 over the LAN on two protocol 3.5 monitors, with the first frame in 1 to 4 seconds. imm streams move back to the LAN when they can ([#197](https://github.com/thekoma/aventproxy/pull/197)), and imm asks for 1080p too (Luuk Visser, [#199](https://github.com/thekoma/aventproxy/pull/199)).
- The picture now plays on Apple clients (the iOS app, Safari, QuickTime), and a viewer joining a running stream gets a full frame in about a second instead of waiting for the next one (Piotr Zieliński, [#215](https://github.com/thekoma/aventproxy/pull/215), [#214](https://github.com/thekoma/aventproxy/issues/214)).
- The image is distroless and starts with `avent-webrtc-bridge supervise`, which replaces `run.sh`. There is no shell in the container any more, so `docker exec … sh` no longer works ([#171](https://github.com/thekoma/aventproxy/pull/171), [#124](https://github.com/thekoma/aventproxy/issues/124)).
- A malformed 3-byte frame from a 3.3 monitor no longer crashes the bridge (Luuk Visser, [#213](https://github.com/thekoma/aventproxy/pull/213)).
- UDP talkback audio is accepted only from the client's own address ([#192](https://github.com/thekoma/aventproxy/pull/192)).
- Smaller fixes: a closed connection is no longer logged as an RTSP error ([#198](https://github.com/thekoma/aventproxy/pull/198)), a clearer error while waiting for the answer to an offer (Luuk Visser, [#181](https://github.com/thekoma/aventproxy/pull/181)), the talkback option text names `on_demand` as the default (Luuk Visser, [#177](https://github.com/thekoma/aventproxy/pull/177)).
- Libraries: pion/webrtc 4.2.30, pion/ice 4.4.10, pion/interceptor 0.1.53, pion/rtcp 1.2.21, golang.org/x/net 0.65.0, golang.org/x/term 0.49.0 and kcp-go 5.7.12 ([#219](https://github.com/thekoma/aventproxy/pull/219)).

### Docs

- `standalone/` has a login script and a guide for running the bridge without Home Assistant, with Homebridge (d3likafa, [#208](https://github.com/thekoma/aventproxy/pull/208)). The README explains the status light, pairing and reset (Luuk Visser, [#200](https://github.com/thekoma/aventproxy/pull/200)).

### Thank you, 2026

**Luuk Visser** (@luukvisser) sent 43 pull requests this year. LAN streaming on 3.3 and 3.4 at 1080p, the stream path sensor, the RTSP password, the cloud fallback, sound in Home Assistant's player, two-way audio over the LAN and the timer sensors are his, measured on his own SCD923 and SCD951. More than half of this release carries his name, and I'm very grateful for it.

**Leonard Pitzu** (@leonardpitzu) started streaming without the cloud. His work on the LAN channel ([#51](https://github.com/thekoma/aventproxy/issues/51)) is the base of every local stream, and he is co-author of 19 commits, from the 3.5 frames to the ICE and KCP media.

Code and fixes:
- Piotr Zieliński (@zett93): the picture on Apple clients and fast joins ([#214](https://github.com/thekoma/aventproxy/issues/214), [#215](https://github.com/thekoma/aventproxy/pull/215))
- David Haasnoot (@Daafip): your own lullabies ([#134](https://github.com/thekoma/aventproxy/pull/134))
- Matyas Kone (@MatyasK): a sleep session that stays while the baby stays in bed ([#207](https://github.com/thekoma/aventproxy/pull/207))
- d3likafa (@d3likafa): the bridge without Home Assistant ([#208](https://github.com/thekoma/aventproxy/pull/208))
- Kenny Hietbrink (@dev): the `get_sleep_history` action and SenseIQ breathing on the SCD971/26 ([#108](https://github.com/thekoma/aventproxy/pull/108), [#109](https://github.com/thekoma/aventproxy/pull/109))
- Krzysztof Czajkowski (@czaja): lullabies on the SCD953P ([#116](https://github.com/thekoma/aventproxy/pull/116))
- Steeven85 (@Steeven85): SenseIQ breathing, sleep session and presence ([#87](https://github.com/thekoma/aventproxy/pull/87))
- Aksolotl123 (@Aksolotl123): RTSP on localhost by default ([#90](https://github.com/thekoma/aventproxy/pull/90)) and a careful security review ([#159](https://github.com/thekoma/aventproxy/issues/159) to [#162](https://github.com/thekoma/aventproxy/issues/162))
- @baldyga-szymon: one RTP timestamp per video frame ([#88](https://github.com/thekoma/aventproxy/pull/88))
- Daniel (@dYn36): SD H.264 streams that start ([#81](https://github.com/thekoma/aventproxy/pull/81))
- Denis (@DenisPryt): reconnecting with a client attached ([#68](https://github.com/thekoma/aventproxy/issues/68), [#69](https://github.com/thekoma/aventproxy/pull/69))
- Paulo Antunes (@pantunes): no more replayed sound events ([#65](https://github.com/thekoma/aventproxy/pull/65))
- Daniel Jansen (@djansen1987): the bridge image on Debian 13 ([#124](https://github.com/thekoma/aventproxy/pull/124))
- Wessel Blokzijl (@rwblokzijl): video forwarded in order ([#112](https://github.com/thekoma/aventproxy/pull/112))
- Adam Vyborny (@AdamVyborny): duplicate streams at bridge start ([#97](https://github.com/thekoma/aventproxy/issues/97))

Tests, logs and reports, often from a monitor I don't have:
- @ngandhy: BabyIQ data ([#74](https://github.com/thekoma/aventproxy/issues/74)) and the first 1080p on protocol 3.5
- @FallenRiteMonk: the SCD860, since July ([#59](https://github.com/thekoma/aventproxy/issues/59))
- @GoncaloRibeiro11: lullabies on product 7d9t…, with history and DPS tables ([#189](https://github.com/thekoma/aventproxy/issues/189))
- @andreacoppini: an NVR that tears down and asks again ([#129](https://github.com/thekoma/aventproxy/issues/129))
- @marklunn93: `ipc_cat` on the SCD971 ([#212](https://github.com/thekoma/aventproxy/issues/212))
- @dxmnkd316: individual sleep sessions ([#153](https://github.com/thekoma/aventproxy/issues/153))
- @strangerinusall: the SCD923/26 ([#127](https://github.com/thekoma/aventproxy/issues/127))
- @dllaurent: SCD923 lullaby ids ([#93](https://github.com/thekoma/aventproxy/issues/93))
- @simonbrunou: the track picker on kzm54… ([#91](https://github.com/thekoma/aventproxy/issues/91))
- @michalslemr-max: the SCD973/26 stalling at DESCRIBE ([#89](https://github.com/thekoma/aventproxy/issues/89))
- @schinken-tio: a camera flapping between unavailable and idle ([#62](https://github.com/thekoma/aventproxy/issues/62))
- @progrobin: motion and sound on the SCD951 and SCD953 ([#61](https://github.com/thekoma/aventproxy/issues/61))
- @saleen06688: `cannot_connect` at login ([#58](https://github.com/thekoma/aventproxy/issues/58))
- @AndreasKzk: re-adding a camera ([#52](https://github.com/thekoma/aventproxy/issues/52))
- @SVD85: several cameras, and the video API ([#35](https://github.com/thekoma/aventproxy/issues/35), [#48](https://github.com/thekoma/aventproxy/issues/48))
- @vikdb: the SCD953/26 ([#42](https://github.com/thekoma/aventproxy/issues/42))
- @jonasv05: sound alerts ([#34](https://github.com/thekoma/aventproxy/issues/34))
- @juulie: the first SCD951 ([#33](https://github.com/thekoma/aventproxy/issues/33))
- @rlesniak, @ajkblue, @ChristiaanW123, @mrmannetje, @DeutscheMark, @bojanmk1, @supercairos and @m0n0rail, for tests and answers on [#40](https://github.com/thekoma/aventproxy/issues/40), [#42](https://github.com/thekoma/aventproxy/issues/42), [#44](https://github.com/thekoma/aventproxy/issues/44), [#62](https://github.com/thekoma/aventproxy/issues/62), [#72](https://github.com/thekoma/aventproxy/issues/72) and [#75](https://github.com/thekoma/aventproxy/issues/75)

Thanks also to everyone who installed an rc and never had a reason to write: no news was good news 🙂

I'm sure I've missed someone. If that's you, I'm sorry. Tell me on any issue and I'll add you.

## 2026.11.2

Update the integration and this card together. The bridge has one small change; the rest is in the integration.

When the Tuya cloud fails while the monitor has a LAN session, the integration now logs one warning and keeps working over the LAN: a command that reached the monitor over the LAN is no longer copied to the cloud, and a copy that fails no longer turns that command into an error (Luuk Visser, [#173](https://github.com/thekoma/aventproxy/pull/173)). On an SCD973 on protocol 3.3 running 2026.11.2-rc1, a real cloud outage gave that one warning, and the monitor stayed available over the LAN. A command made just after the cloud comes back, before the next poll, is not copied either. If a switch flips back on that poll on your monitor, please report it on [#110](https://github.com/thekoma/aventproxy/issues/110) with your monitor model and firmware.

**Integration**
- Two monitors with the same name each show their own stream. Before, both camera entities pulled the first monitor's stream. The second monitor's device name gets the suffix the bridge already gives its stream path, such as "Philips Avent Baby Monitor f6e5d4"; entity ids do not change (Luuk Visser, [#140](https://github.com/thekoma/aventproxy/pull/140)).
- Snapshots read the bridge over TCP, so they also work when Home Assistant reaches the bridge through a published Docker port (Luuk Visser, [#172](https://github.com/thekoma/aventproxy/pull/172)).
- The integration's polls and commands to the Tuya cloud give up after 30 seconds instead of 5 minutes, and the outage warning names the error type when the error has no message (Luuk Visser, [#173](https://github.com/thekoma/aventproxy/pull/173)).
- A login the cloud no longer accepts, while a LAN session keeps the monitor available, gets its own warning, `Tuya session for <camera> is no longer valid`, instead of the generic outage line (Luuk Visser, [#175](https://github.com/thekoma/aventproxy/pull/175)).
- A reauthentication reloads the integration once instead of twice, and saving the options without a change no longer reloads it (Luuk Visser, [#174](https://github.com/thekoma/aventproxy/pull/174)).

**Add-on**
- A failed bridge start logs its error without the bridge's full list of options after it ([#170](https://github.com/thekoma/aventproxy/pull/170)).

## 2026.11.1

Update the integration and this card together.

The integration now counts a LAN heartbeat that the monitor leaves unanswered as a failure, and reconnects, so a monitor that stops answering no longer keeps looking connected with its last values (Luuk Visser, [#144](https://github.com/thekoma/aventproxy/pull/144)). It was measured on protocol 3.4 and, through 2026.11.1-rc1, checked on an SCD973 on protocol 3.3: one LAN session, no unanswered heartbeat. If a monitor on 3.3 reconnects every 10 to 20 seconds after this update, with `LAN heartbeat not answered` in the integration's debug log, please report it on [#110](https://github.com/thekoma/aventproxy/issues/110).

**Add-on**
- The add-on no longer stops when the bridge exits with an error, for example when the network is not up yet after a reboot. The bridge is restarted on any exit, with a delay that grows from 5 seconds to 5 minutes while it keeps failing. The add-on also waits for the integration's config instead of exiting without a message, and picks up an integration that was removed and added again ([#159](https://github.com/thekoma/aventproxy/issues/159)).
- `/config` is mapped read-only, and the bridge keeps its saved session data in `/data`, so it survives a rebuilt container ([#160](https://github.com/thekoma/aventproxy/issues/160)).
- Stopping or restarting the add-on no longer takes minutes when the Tuya MQTT broker is unreachable: a stream start still waiting for the cloud is cancelled. An MQTT connect already under way can still hold the stop for up to 10 seconds ([#162](https://github.com/thekoma/aventproxy/issues/162)).
- Smaller bridge fixes from the same report: an RTSP client whose first request is `TEARDOWN` is disconnected at once, an `rtsp_bind_address` of only spaces means localhost instead of every interface, a refused login is reported as an error, and a failed HEVC data channel no longer crashes the bridge ([#162](https://github.com/thekoma/aventproxy/issues/162)).
- A quieter log: a client that closes its RTSP connection after a reply is logged at debug level, not as an error ([#129](https://github.com/thekoma/aventproxy/issues/129)), and so are MQTT frames for a session that already ended (Luuk Visser, [#150](https://github.com/thekoma/aventproxy/pull/150)).

**Integration**
- A camera that another account shared to yours is found. Discovery only looked in the account's own homes ([#127](https://github.com/thekoma/aventproxy/issues/127)). Not yet tried on an account with a shared camera.
- If the cloud refuses one monitor, the others still start (Luuk Visser, [#152](https://github.com/thekoma/aventproxy/pull/152)). A setup whose camera discovery fails on a network error is retried instead of ending with no cameras (Luuk Visser, [#148](https://github.com/thekoma/aventproxy/pull/148)).
- Snapshots work for a monitor whose name contains an apostrophe, such as "Baby's room" (Luuk Visser, [#141](https://github.com/thekoma/aventproxy/pull/141)).
- On the LAN (Luuk Visser):
  - A monitor that is not on the LAN is warned about once, and the retries back off to once a minute ([#143](https://github.com/thekoma/aventproxy/pull/143)).
  - Once a monitor has had a keyed LAN session (3.4 or 3.5), the integration no longer falls back to 3.3 for it. A monitor that later moves back to 3.3 needs the integration added again ([#146](https://github.com/thekoma/aventproxy/pull/146)).
  - Alarms that the monitor pushes over the LAN fire even when the monitor's clock is off ([#147](https://github.com/thekoma/aventproxy/pull/147)).
- Several commands in quick succession no longer postpone the cloud poll, and with it the alerts that only the poll brings (Luuk Visser, [#138](https://github.com/thekoma/aventproxy/pull/138)).
- Diagnostics and debug logs hide the monitor's MAC address (Luuk Visser, [#137](https://github.com/thekoma/aventproxy/pull/137)).
- The "no cameras" error says to reload the integration, which runs the discovery again, instead of pointing to a reconfigure step that does not exist ([#132](https://github.com/thekoma/aventproxy/pull/132)).

## 2026.11.0

Update the integration and this card together. The bridge streams over the LAN only with the protocol version that the integration writes into its config.

### Fixed

- The RTSP server could stop answering every client until the add-on was restarted, while the add-on still showed as started. A viewer that stopped reading its stream held the stream up, and the next client to leave then held up the whole server. A viewer that stops reading for 5 s is now dropped, and a client that leaves no longer holds up the others. This is likely the hang an NVR ran into after its TEARDOWN ([#129](https://github.com/thekoma/aventproxy/issues/129)).
- RTSP clients that keep their session alive with `GET_PARAMETER`, such as Ajax NVRs, get `200 OK` instead of `501 Not Implemented`, and a request that carries a body no longer drops the connection ([#129](https://github.com/thekoma/aventproxy/issues/129)).
- RTSP viewers no longer stall at DESCRIBE while their camera's stream starts ([#89](https://github.com/thekoma/aventproxy/issues/89), [#97](https://github.com/thekoma/aventproxy/issues/97)).
- With two or more cameras, one MQTT connection serves all of them. Each camera's start used to cut the other's off.
- A cloud session that carries no media for 20 s is replaced, with the warning `Cloud session for <camera> is up but carried no media in 20s`. A session that carries only audio, as in privacy mode, is kept.
- Video packets that Wi-Fi delivers out of order are put back in order, which removes a smeared, green lower half of the picture until the next keyframe (Wessel Blokzijl, [#112](https://github.com/thekoma/aventproxy/pull/112)).
- Viewers keep the picture when a cloud retry replaces the session, RTSP over UDP works from another machine, and audio is timed by its samples, which may stop crackle.
- A start that times out says what it waited for, on the `Failed to start WebRTC bridge` line.
- A temporary bridge config that a crash left in `/config` is removed.
- In the integration:
  - SCD953P on firmware 2.4.1: picking a lullaby plays it, and the track select shows the track that plays (czaja, [#116](https://github.com/thekoma/aventproxy/pull/116)).
  - SCD971/26: the SenseIQ nightly summary shows light, deep and awake time instead of zeros (Kenny, [#108](https://github.com/thekoma/aventproxy/pull/108)).
  - On protocol 3.3, LAN pushes no longer delay the cloud poll, and with it the motion and sound alerts.
  - A lullaby next or previous no longer skips tracks when the monitor answers slowly.
  - While the integration's LAN session is up, a cloud outage leaves the entities available, and a re-paired monitor is picked up without restarting Home Assistant.

### New

- **Local streaming ([#51](https://github.com/thekoma/aventproxy/issues/51)).** Ported from Leonard Pitzu's fork, with his measurements. On monitors that speak Tuya LAN protocol 3.5, the bridge negotiates the stream with the monitor over your network and uses cloud signalling only when that fails. Each failure in a row doubles how long it waits before trying the LAN again, up to an hour. Monitors on 3.3, such as an SCD973 on firmware 1.4.0, stay on cloud signalling, and the video of such a stream usually travels over your LAN already. The integration option **LAN streaming**, on by default, turns it off. The bridge log says `Streaming <camera> with LAN signalling` or `Not using LAN signalling for <camera>: protocol 3.3`.
- **Alerts on protocol 3.4 and newer.** The integration keeps a LAN session with the monitor, gets motion and sound alarms pushed within seconds, and sends commands locally. On a 3.5 monitor, which runs one detector at a time, turning Motion Alert on turns Sound Alert off ([#110](https://github.com/thekoma/aventproxy/issues/110)). Not tested here on a 3.4 or 3.5 monitor.
- **Talk from Home Assistant 2026.11 (experimental).** With **Two-way audio (talkback)** on in the integration, the camera tells Home Assistant 2026.11 that it takes audio, and the camera dialog shows a microphone once the two-way audio preview is on under Settings → System → Labs. It needs HTTPS and a WebRTC stream; an older Home Assistant ignores it.
  - New option `talkback_mode`, `on_demand` by default. The stream stays one-way, and while audio arrives on the RTSP backchannel the bridge opens a second, two-way session, which it closes 3 seconds after the audio stops. A playing lullaby pauses only while that session is open, and the first second or two of a talk are lost while it opens. `session` keeps the 2026.10.0 behaviour, where every stream with talkback on asks the monitor for two-way audio.
  - The talk audio reaches the monitor as 16 kHz PCM, the format it plays. G.711 came out as hissing on an SCD923/26 and an SCD951/26 (Luuk Visser, [#111](https://github.com/thekoma/aventproxy/pull/111)).
  - The log says `Talking to <camera>: the two-way session took …` and `Stopped talking to <camera> …`.
- **New option `cloud_transport` (experimental, [#72](https://github.com/thekoma/aventproxy/issues/72), [#59](https://github.com/thekoma/aventproxy/issues/59)).** `webrtc`, the default, changes nothing. With `imm`, a stream that does not take the LAN first tries the Philips app's own transport over cloud signalling, and falls back to webrtc when that fails. On an SCD973 on firmware 1.4.0 (protocol 3.3) and on an SCD953P, a playing lullaby kept playing, where the webrtc session stops it until the stream closes. It needs the monitor on your local network. The log says `Streaming <camera> with imm over cloud signalling`, or one warning names the step that failed and that camera skips imm for 5 minutes. Please report on #72 with your monitor model and firmware.
- **SenseIQ (Steeven85, [#87](https://github.com/thekoma/aventproxy/pull/87)).** Monitors with SenseIQ get sleep and presence entities: Baby Detected, Baby Moving, Breathing rate, Sleep stage (awake, light, deep, out of bed, settling), the sleep duration and a nightly summary. They also get switches for SenseIQ, the awake alert and the cry alert, and the delay before the awake alert. Each entity appears when its data first arrives. On a monitor that pushes its status over the LAN, Baby Detected turns off a minute after the pushes stop, and Breathing rate reads unknown ([#74](https://github.com/thekoma/aventproxy/issues/74)).
- New action `philips_avent.get_sleep_history` (Kenny, [#109](https://github.com/thekoma/aventproxy/pull/109)). It returns the SenseIQ daily summary for a range of days, each session with its stage timeline. The cloud keeps about 30 days.

### Changed

- The image runs on Debian 13 (trixie) instead of Debian 12 (bookworm), which security scanners flagged for packages the bridge never uses (Daniel Jansen, [#124](https://github.com/thekoma/aventproxy/pull/124)).

If something broke, turn off **LAN streaming** and set `cloud_transport` back to `webrtc`, then open an issue with your monitor model, firmware, the integration diagnostics and the bridge log.

## 2026.10.0

### ⚠️ BREAKING CHANGE: read this before updating

**The RTSP stream is now only reachable from this host.** The bridge's RTSP
server has no password, so it now listens on `localhost` (127.0.0.1 and ::1)
instead of every network interface. Until now, anyone on your network could
watch and hear the camera at `rtsp://<your-HA-address>:38554/<camera>`.

**Nothing to do** if Home Assistant opens the stream at the default
`rtsp://localhost:38554/...`, which is the standard setup.

**You must change a setting** if any of these applies to you:

- you open the stream from another machine: VLC, Frigate, Scrypted or
  HomeKit through Scrypted, a separate go2rtc;
- you set the integration's **Bridge host** option to this machine's IP
  address instead of `localhost`.

To restore access, set the add-on option **RTSP bind address** to `0.0.0.0`
(every interface) or to a specific address, save, and restart the add-on.
Then restrict port 38554 on your network, because the stream has no password.

### Fixed

- HomeKit through Scrypted froze on the first frame of the live view, and
  Scrypted lost the pre-roll of HomeKit Secure Video clips. Every packet of a
  video frame now carries the same RTP timestamp, and the parameter sets
  injected before each keyframe get consecutive sequence numbers (#88).
- An SD H.264 stream never reported that it had started, which left the
  camera locked and stalled every later client before it got an answer (#81).

### Changed

- Built with Go 1.27, pion/webrtc 4.2.23 and the matching pion libraries.
