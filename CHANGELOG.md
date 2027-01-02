# Changelog

## [0.28.2](https://github.com/mikomiel/exactmerge/compare/v0.28.1...v0.28.2) (2027-01-02)


### Bug Fixes

* **cli:** make --help and --pr/--text usage errors readable ([#435](https://github.com/mikomiel/exactmerge/issues/435)) ([781057c](https://github.com/mikomiel/exactmerge/commit/781057cf23b9e770aa49d22b5bcdc1a7c1a505ed))

## [0.28.1](https://github.com/mikomiel/exactmerge/compare/v0.28.0...v0.28.1) (2027-01-01)


### Bug Fixes

* **forgejo:** reject control characters in Forgejo tokens ([#431](https://github.com/mikomiel/exactmerge/issues/431)) ([b78fecd](https://github.com/mikomiel/exactmerge/commit/b78fecd10e45dbe96f6f8642274c3c1c5ed6bb24))

## [0.28.0](https://github.com/mikomiel/exactmerge/compare/v0.27.0...v0.28.0) (2027-01-01)


### Features

* **policy:** accept vethead clean-refresh review markers ([#427](https://github.com/mikomiel/exactmerge/issues/427)) ([6484184](https://github.com/mikomiel/exactmerge/commit/64841844b29552fb51e6f9c0d6a74fbc66341bec)), refs [#426](https://github.com/mikomiel/exactmerge/issues/426)


### Bug Fixes

* mark narrowed candidate approved on an older base ([#425](https://github.com/mikomiel/exactmerge/issues/425)) ([e3fde82](https://github.com/mikomiel/exactmerge/commit/e3fde825160569795ff904f483bb0682e24f74b9))

## [0.27.0](https://github.com/mikomiel/merge-guard/compare/v0.26.4...v0.27.0) (2027-01-01)


### ⚠ BREAKING CHANGES

* rename the product to ExactMerge ([#421](https://github.com/mikomiel/merge-guard/issues/421))

### Features

* read the Forgejo token from a file ([#419](https://github.com/mikomiel/merge-guard/issues/419)) ([3778b41](https://github.com/mikomiel/merge-guard/commit/3778b41528fe1914f18bfad7524ccd0b676d379c))
* rename the product to ExactMerge ([#421](https://github.com/mikomiel/merge-guard/issues/421)) ([f42871d](https://github.com/mikomiel/merge-guard/commit/f42871d3c281a2c373c1727d8e1a9bc47deb9f8f))


### Bug Fixes

* keep the proxy and certificate settings of Git for fetches ([#418](https://github.com/mikomiel/merge-guard/issues/418)) ([680c79a](https://github.com/mikomiel/merge-guard/commit/680c79a950fc4f6bebad00e4ba9cd3e2098cee1c))

## [0.26.4](https://github.com/mikomiel/merge-guard/compare/v0.26.3...v0.26.4) (2026-12-31)


### Bug Fixes

* **identifiers:** require a boundary before estate-absolute-path ([#415](https://github.com/mikomiel/merge-guard/issues/415)) ([6ed1439](https://github.com/mikomiel/merge-guard/commit/6ed143907883dd66bd9a968c9d96a4529ac9c067))
* **review:** accept the review-guard markers for a clean refresh ([#414](https://github.com/mikomiel/merge-guard/issues/414)) ([a9b66ec](https://github.com/mikomiel/merge-guard/commit/a9b66ece70f3d916defa32f4b71ba9610d1d1ea9))

## [0.26.3](https://github.com/mikomiel/merge-guard/compare/v0.26.2...v0.26.3) (2026-12-31)


### Bug Fixes

* **queue:** log the HTTP status of a refusal that halts a batch ([#407](https://github.com/mikomiel/merge-guard/issues/407)) ([d6e0b97](https://github.com/mikomiel/merge-guard/commit/d6e0b97669170716afcc5906cfba5d8e374ebe16))

## [0.26.2](https://github.com/mikomiel/merge-guard/compare/v0.26.1...v0.26.2) (2026-12-31)


### Bug Fixes

* **advance:** treat an incomplete file list as a decision ([#402](https://github.com/mikomiel/merge-guard/issues/402)) ([01f06b0](https://github.com/mikomiel/merge-guard/commit/01f06b0d4f6c4898b5b0b9668a31283f5277c5b2))
* **gate:** judge the last approval again before a write ([#399](https://github.com/mikomiel/merge-guard/issues/399)) ([6078b42](https://github.com/mikomiel/merge-guard/commit/6078b42efd2c4530f78855899fdf2208dd7d3ea9))
* **queue:** show the queue text again after an unproven last text ([#400](https://github.com/mikomiel/merge-guard/issues/400)) ([fa6b34e](https://github.com/mikomiel/merge-guard/commit/fa6b34e316c5cf7effb2c1489dddb6e19af8f890))

## [0.26.1](https://github.com/mikomiel/merge-guard/compare/v0.26.0...v0.26.1) (2026-12-31)


### Bug Fixes

* **queue:** write the last queue text again until it is proven ([#397](https://github.com/mikomiel/merge-guard/issues/397)) ([9577a52](https://github.com/mikomiel/merge-guard/commit/9577a525a385d66700a1812b6f601158a8b63b6c))

## [0.26.0](https://github.com/mikomiel/merge-guard/compare/v0.25.0...v0.26.0) (2026-12-31)


### ⚠ BREAKING CHANGES

* **advance:** the output, the field and the reason `advanced` are gone. A workflow that reads the old output gets an empty value and no error. `docs/pin-bump.md` has a section from 0.25.0 to 0.26.0 with the search and the change.

### Bug Fixes

* **advance:** report a requested update, not a completed one ([#396](https://github.com/mikomiel/merge-guard/issues/396)) ([6540eca](https://github.com/mikomiel/merge-guard/commit/6540eca98b9aca5f3ea3c21eae76f883469cd292))
* **queue:** end the record of a staging pull request with queue=done ([#394](https://github.com/mikomiel/merge-guard/issues/394)) ([326b14b](https://github.com/mikomiel/merge-guard/commit/326b14b3939ca92d77fe1b90536ce08bfc069307))

## [0.25.0](https://github.com/mikomiel/merge-guard/compare/v0.24.0...v0.25.0) (2026-12-30)


### Features

* **review:** let a person approve last for an outside author ([#392](https://github.com/mikomiel/merge-guard/issues/392)) ([07e1373](https://github.com/mikomiel/merge-guard/commit/07e137374e38c0f0c3ca9b6b1327eff1a83402e4))


### Bug Fixes

* **review:** let a pull request of the repository decide a head it shares with a fork ([#389](https://github.com/mikomiel/merge-guard/issues/389)) ([9bba679](https://github.com/mikomiel/merge-guard/commit/9bba6790bb9b08e3eb1e19d94ad37dd5009fdfe7))

## [0.24.0](https://github.com/mikomiel/merge-guard/compare/v0.23.0...v0.24.0) (2026-12-30)


### ⚠ BREAKING CHANGES

* support Python 3.13, 3.14 and 3.15 ([#384](https://github.com/mikomiel/merge-guard/issues/384))
* **actions:** `release-python` builds and tests your package on Python 3.14 instead of 3.12. If your repository limits the allowed actions, allow `actions/setup-python` for `go-check`, the `release-*` actions and `fork-scan`.

### Features

* **actions:** run the gate and the release actions on Python 3.14 ([892416d](https://github.com/mikomiel/merge-guard/commit/892416d4f3ed5db184987fe84a8f030e7c9ed02d))
* **advance:** wait for new checks to start and add doctor checks ([#386](https://github.com/mikomiel/merge-guard/issues/386)) ([6cbaaff](https://github.com/mikomiel/merge-guard/commit/6cbaaffd56488dbbaff5307b638d991e28236797))
* **engine:** add advance mode, CLI, and action output ([#377](https://github.com/mikomiel/merge-guard/issues/377)) ([dd41a62](https://github.com/mikomiel/merge-guard/commit/dd41a623ee178ffada7c701abe1f811838ece106))
* **policy:** add [advance] config and update_branch adapter method ([#363](https://github.com/mikomiel/merge-guard/issues/363)) ([ad41599](https://github.com/mikomiel/merge-guard/commit/ad41599192d3c63af58d9e7034662e230cd9ac1f))
* support Python 3.13, 3.14 and 3.15 ([#384](https://github.com/mikomiel/merge-guard/issues/384)) ([ca11480](https://github.com/mikomiel/merge-guard/commit/ca114801dd18d1d087426a539fecefc9f0eb9fe4))


### Bug Fixes

* **batch:** count a refreshed pull request that is behind again ([#385](https://github.com/mikomiel/merge-guard/issues/385)) ([904b7f8](https://github.com/mikomiel/merge-guard/commit/904b7f87559e84c399773546f7a121d119ac4986))
* **content:** match identifiers next to escaped text ([#379](https://github.com/mikomiel/merge-guard/issues/379)) ([53d958f](https://github.com/mikomiel/merge-guard/commit/53d958f4e1634cc247ef09160d54300d0b2a6b51))
* **engine:** skip proof-only reads for uncached pairs past budget ([#364](https://github.com/mikomiel/merge-guard/issues/364)) ([1bf1733](https://github.com/mikomiel/merge-guard/commit/1bf1733517a535933f4bfbfd9afcbf07726db66a))
* **github:** read a long list of open pull requests twice ([#380](https://github.com/mikomiel/merge-guard/issues/380)) ([4b88c7f](https://github.com/mikomiel/merge-guard/commit/4b88c7fd1cef42cd2604689f6c71a20fe302a8be))
* **queue:** do not let drafts or failed reads hold back a ready pull request ([#376](https://github.com/mikomiel/merge-guard/issues/376)) ([b8ba0aa](https://github.com/mikomiel/merge-guard/commit/b8ba0aab453c1651847a95e3d6921bc41d44d332))
* **queue:** let an unusable read stop only its own pull request ([#381](https://github.com/mikomiel/merge-guard/issues/381)) ([2fe5c7b](https://github.com/mikomiel/merge-guard/commit/2fe5c7b18e1c1feb17893c362e13fe5b6b903fa8))
* **queue:** name the failed run and the deploy hold in the status of a red park ([#372](https://github.com/mikomiel/merge-guard/issues/372)) ([c2c7a48](https://github.com/mikomiel/merge-guard/commit/c2c7a48059ed8f70e1c30bbdafb703b64c7e6af0))
* **queue:** persist consent and refreshed_head on ordinary refresh ([#359](https://github.com/mikomiel/merge-guard/issues/359)) ([b2766ab](https://github.com/mikomiel/merge-guard/commit/b2766abb4eb317354c8604ebe295c64df0ecc244))
* **queue:** report batch_waiting status and exclude staging PR from holds ([#365](https://github.com/mikomiel/merge-guard/issues/365)) ([4d8d531](https://github.com/mikomiel/merge-guard/commit/4d8d5311880bc5e9e9b01c5f5bacd2c2cc372a05))
* **queue:** save a new wait at once and drop a finished staging pull request ([#375](https://github.com/mikomiel/merge-guard/issues/375)) ([141a9b3](https://github.com/mikomiel/merge-guard/commit/141a9b37c155d99f9bb2c4c749626f98112a08e8))
* **release:** refuse a wheel of the project with another version ([#373](https://github.com/mikomiel/merge-guard/issues/373)) ([63a11ec](https://github.com/mikomiel/merge-guard/commit/63a11ec5356bdf1758045f731f8dd2c7574e4a54))

## [0.23.0](https://github.com/mikomiel/merge-guard/compare/v0.22.0...v0.23.0) (2026-12-30)


### Features

* **doctor:** warn on invalid workflow names, gate_context, and ordinary paths ([#326](https://github.com/mikomiel/merge-guard/issues/326)) ([166ee5a](https://github.com/mikomiel/merge-guard/commit/166ee5a903c7ee6efb2ef97f71ad22c4d43da822))
* **git-proof:** allow opt-in clean refresh across shared ordinary files ([#357](https://github.com/mikomiel/merge-guard/issues/357)) ([40a10de](https://github.com/mikomiel/merge-guard/commit/40a10de019392016b74a13278088855fba0a8fef))
* **io:** record forge, git, and gate operation calls per phase ([#331](https://github.com/mikomiel/merge-guard/issues/331)) ([629929d](https://github.com/mikomiel/merge-guard/commit/629929dc0d9eee8cb5bf5caccabb0867d3eec472))
* **queue:** add conditional short linger window to Coalesce batching ([#351](https://github.com/mikomiel/merge-guard/issues/351)) ([da01843](https://github.com/mikomiel/merge-guard/commit/da01843ac359a40cb7549c3c23ddf416acbd0c24)), refs [#332](https://github.com/mikomiel/merge-guard/issues/332)
* **queue:** add EvidenceAdmission and admit_evidence owner ([#338](https://github.com/mikomiel/merge-guard/issues/338)) ([1b65121](https://github.com/mikomiel/merge-guard/commit/1b651215f68bfa926af0ebfcb3587f978f8359ef))
* **queue:** add linger_seconds config and linger_since state field (Refs [#332](https://github.com/mikomiel/merge-guard/issues/332)) ([#350](https://github.com/mikomiel/merge-guard/issues/350)) ([14e5ecd](https://github.com/mikomiel/merge-guard/commit/14e5ecd29448096d1cd936566bee269566f366da))
* **queue:** honor optional batch_isolated signal before batch_open ([#343](https://github.com/mikomiel/merge-guard/issues/343)) ([fec2439](https://github.com/mikomiel/merge-guard/commit/fec2439a4cc8b1d2eb21ccb8328982010549c690))
* **queue:** record per-pass phase timings, I/O counts, and inspected tiers ([#336](https://github.com/mikomiel/merge-guard/issues/336)) ([6614bfc](https://github.com/mikomiel/merge-guard/commit/6614bfcde8c6584c3bed8ce6ba6fead7116fe241))


### Bug Fixes

* **doctor:** escape text names and reject C1 controls in workflow names ([#328](https://github.com/mikomiel/merge-guard/issues/328)) ([466ec94](https://github.com/mikomiel/merge-guard/commit/466ec948a1e12e4e6de6c48360a37ec23b083d1f))
* **engine:** reuse clean-refresh Git proof per immutable SHA tuple ([#352](https://github.com/mikomiel/merge-guard/issues/352)) ([2249a48](https://github.com/mikomiel/merge-guard/commit/2249a487c68c11253bc75ea62cc7ea8cb054e532)), refs [#344](https://github.com/mikomiel/merge-guard/issues/344)
* **evidence:** fast-fail _missing_profile on non-int run id ([#341](https://github.com/mikomiel/merge-guard/issues/341)) ([c0bb34d](https://github.com/mikomiel/merge-guard/commit/c0bb34d39134a2f7c899aba6b73ccf80692a4cf1))
* **evidence:** handle startup_failure in CI evidence ([#317](https://github.com/mikomiel/merge-guard/issues/317)) ([61188c9](https://github.com/mikomiel/merge-guard/commit/61188c9abc2cdfb19e9b173530cfff4df4e2d09b))
* **examples:** slow idle review schedule and skip scheduled review in merge ([#321](https://github.com/mikomiel/merge-guard/issues/321)) ([4fbd841](https://github.com/mikomiel/merge-guard/commit/4fbd8413bacc87b2b74384b01fe2a2e598439338)), refs [#220](https://github.com/mikomiel/merge-guard/issues/220)
* **github:** fail closed on GraphQL errors and deduplicate helper ([#323](https://github.com/mikomiel/merge-guard/issues/323)) ([6856f2f](https://github.com/mikomiel/merge-guard/commit/6856f2fd7ac49416d3d10198c899fe1aa2c0e84d)), refs [#224](https://github.com/mikomiel/merge-guard/issues/224)
* **policy:** reject dot segments in repository.name ([#325](https://github.com/mikomiel/merge-guard/issues/325)) ([52baa6a](https://github.com/mikomiel/merge-guard/commit/52baa6a83c267f7b00b866267ee82612b276841a)), refs [#222](https://github.com/mikomiel/merge-guard/issues/222)
* **queue:** clamp reported head_wait_s and park_wait_s at zero ([#353](https://github.com/mikomiel/merge-guard/issues/353)) ([6aad63f](https://github.com/mikomiel/merge-guard/commit/6aad63f41b427fbee673749733b5b4b2ab638de3)), refs [#345](https://github.com/mikomiel/merge-guard/issues/345)
* **queue:** do not park concurrently approved PR as changes_requested ([#342](https://github.com/mikomiel/merge-guard/issues/342)) ([070ba18](https://github.com/mikomiel/merge-guard/commit/070ba18336d62b5aa992c5a111546b5ae3a9a940))
* **release-image:** clean up temporary files on exit ([#322](https://github.com/mikomiel/merge-guard/issues/322)) ([0eaaeb6](https://github.com/mikomiel/merge-guard/commit/0eaaeb63f9c8d97a6e1cfbc584a8f66b140d490d)), refs [#227](https://github.com/mikomiel/merge-guard/issues/227)

## [0.22.0](https://github.com/mikomiel/merge-guard/compare/v0.21.0...v0.22.0) (2026-12-28)


### Features

* add a guard before the writes in the rehearsal of the queue ([#298](https://github.com/mikomiel/merge-guard/issues/298)) ([52c9486](https://github.com/mikomiel/merge-guard/commit/52c94863c5c0ce1bce65c66c6181fe0e8306261f)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* end the turn of a pull request that nobody reviews ([#296](https://github.com/mikomiel/merge-guard/issues/296)) ([c901a3a](https://github.com/mikomiel/merge-guard/commit/c901a3a2546da03a1c7ea652a0a3835c0d408948)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* **policy:** support opt-in allow_clean_refresh with base-tip guard ([#315](https://github.com/mikomiel/merge-guard/issues/315)) ([5b8ec95](https://github.com/mikomiel/merge-guard/commit/5b8ec95c2546095444db3b4cd9f3835ccfed6088))
* **queue:** add multi-repository --pass-file CLI to queue_rehearsal ([#308](https://github.com/mikomiel/merge-guard/issues/308)) ([475fee9](https://github.com/mikomiel/merge-guard/commit/475fee943e2eda2bb746faa8e43a75171c4d0060)), refs [#292](https://github.com/mikomiel/merge-guard/issues/292) [#99](https://github.com/mikomiel/merge-guard/issues/99)
* **queue:** add multi-repository run_pass library ([#307](https://github.com/mikomiel/merge-guard/issues/307)) ([7192188](https://github.com/mikomiel/merge-guard/commit/71921888a00b3bb6e6416c46c9c6b4be45a698db)), refs [#292](https://github.com/mikomiel/merge-guard/issues/292) [#99](https://github.com/mikomiel/merge-guard/issues/99)
* **queue:** add preemption candidate selection and batch skip support ([#302](https://github.com/mikomiel/merge-guard/issues/302)) ([d86474b](https://github.com/mikomiel/merge-guard/commit/d86474ba1973d63f06045c79f59eaa909c740842))
* **queue:** detect preemption on fresh active-row reads ([#305](https://github.com/mikomiel/merge-guard/issues/305)) ([b6750d8](https://github.com/mikomiel/merge-guard/commit/b6750d80019fe1a63cab59f18eba0017855194bd)), refs [#291](https://github.com/mikomiel/merge-guard/issues/291) [#99](https://github.com/mikomiel/merge-guard/issues/99)
* **queue:** parse raised_priorities and add ticket_streak helpers ([#309](https://github.com/mikomiel/merge-guard/issues/309)) ([fd8a686](https://github.com/mikomiel/merge-guard/commit/fd8a6865e4fda5b360b60fef15f8bd9b5f4743b1)), refs [#293](https://github.com/mikomiel/merge-guard/issues/293) [#99](https://github.com/mikomiel/merge-guard/issues/99)
* **queue:** publish and release held status texts in multi-repo pass ([#316](https://github.com/mikomiel/merge-guard/issues/316)) ([787361b](https://github.com/mikomiel/merge-guard/commit/787361b3a65a724e1ec39bc68e19d21754c8c031)), refs [#294](https://github.com/mikomiel/merge-guard/issues/294) [#99](https://github.com/mikomiel/merge-guard/issues/99)
* **queue:** record pass wait metrics and emit queue_decision summary ([#318](https://github.com/mikomiel/merge-guard/issues/318)) ([1d46dd1](https://github.com/mikomiel/merge-guard/commit/1d46dd1bea9d0813dcf3ae4008f37be272ee1d5e)), refs [#294](https://github.com/mikomiel/merge-guard/issues/294) [#99](https://github.com/mikomiel/merge-guard/issues/99)
* **queue:** wire preemption loop in run_turns ([#306](https://github.com/mikomiel/merge-guard/issues/306)) ([314ee71](https://github.com/mikomiel/merge-guard/commit/314ee710bcac8fdda67065273abe30044ed18d18)), refs [#291](https://github.com/mikomiel/merge-guard/issues/291) [#99](https://github.com/mikomiel/merge-guard/issues/99)
* **queue:** wire ticket_streak fairness across election, park give-back, and batches ([#314](https://github.com/mikomiel/merge-guard/issues/314)) ([442b7b8](https://github.com/mikomiel/merge-guard/commit/442b7b86371990c55522bbad37411d7a8046122d)), refs [#293](https://github.com/mikomiel/merge-guard/issues/293) [#99](https://github.com/mikomiel/merge-guard/issues/99)
* run several turns of one repository in the rehearsal ([#300](https://github.com/mikomiel/merge-guard/issues/300)) ([44fab25](https://github.com/mikomiel/merge-guard/commit/44fab2531831b87ca6cf11267ad8663dffe208fb)), refs [#290](https://github.com/mikomiel/merge-guard/issues/290) [#99](https://github.com/mikomiel/merge-guard/issues/99)


### Bug Fixes

* take a damaged read of the queue as a failed read ([#299](https://github.com/mikomiel/merge-guard/issues/299)) ([fcb9bf6](https://github.com/mikomiel/merge-guard/commit/fcb9bf6fe0915456a92f84cf2190f804476e2581)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)

## [0.21.0](https://github.com/mikomiel/merge-guard/compare/v0.20.0...v0.21.0) (2026-12-27)


### Features

* add the queue state format and a command that shows it ([#247](https://github.com/mikomiel/merge-guard/issues/247)) ([d4bda70](https://github.com/mikomiel/merge-guard/commit/d4bda7013a805bbbe73f2583ed1edd7ee6508acc)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* ask for a rerun of the lost CI of the base branch in the rehearsal ([#265](https://github.com/mikomiel/merge-guard/issues/265)) ([3e24524](https://github.com/mikomiel/merge-guard/commit/3e245241f8ec40bf48620140a7495f37c09f96e9)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* elect the next pull request in the rehearsal of the queue ([#266](https://github.com/mikomiel/merge-guard/issues/266)) ([a4c4cf5](https://github.com/mikomiel/merge-guard/commit/a4c4cf5d8574666cf1b4df7049a22e5963e4498d)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* end each wait of the active pull request in the rehearsal ([#269](https://github.com/mikomiel/merge-guard/issues/269)) ([8cf21c8](https://github.com/mikomiel/merge-guard/commit/8cf21c867cdaedba86266c043d3cb2cd48fc3c1b)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* fill a batch with low pull requests and end the park of a new head ([#285](https://github.com/mikomiel/merge-guard/issues/285)) ([ca79cf8](https://github.com/mikomiel/merge-guard/commit/ca79cf842c1ea161b1fcc7fd31baf737dc6cf586)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* follow a recorded batch in the rehearsal of the queue ([#271](https://github.com/mikomiel/merge-guard/issues/271)) ([464f745](https://github.com/mikomiel/merge-guard/commit/464f7455374b15954b5330c26ee996a09a537f7b)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* follow the active pull request in the rehearsal of the queue ([#268](https://github.com/mikomiel/merge-guard/issues/268)) ([bf3eac1](https://github.com/mikomiel/merge-guard/commit/bf3eac17c6737f3ce81c4277fb6d453e69d33c8a)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* give a red base branch only to recoveries in the rehearsal ([#274](https://github.com/mikomiel/merge-guard/issues/274)) ([e21be59](https://github.com/mikomiel/merge-guard/commit/e21be59bbae28e83d829f89eda1e74a7957cfe37)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* let a batch pass an active pull request that waits ([#295](https://github.com/mikomiel/merge-guard/issues/295)) ([3c45431](https://github.com/mikomiel/merge-guard/commit/3c45431e17fe0bb7b943ec004861d9f7fa50bdc5)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* lock and write the queue state, and unpark a pull request ([#249](https://github.com/mikomiel/merge-guard/issues/249)) ([52e5431](https://github.com/mikomiel/merge-guard/commit/52e543161652b3ece91381d7dad34e60b604df08)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* mark the active pull request in the rehearsal of the queue ([#278](https://github.com/mikomiel/merge-guard/issues/278)) ([ae682d2](https://github.com/mikomiel/merge-guard/commit/ae682d27ec0abf742eafe1276fa7ac9d37ccfc0a)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* merge a green batch in the rehearsal of the queue ([#275](https://github.com/mikomiel/merge-guard/issues/275)) ([7d9808a](https://github.com/mikomiel/merge-guard/commit/7d9808affa5b7afbe3d5b35c3a1e7f897c313fa2)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* merge the active pull request in the rehearsal of the queue ([#279](https://github.com/mikomiel/merge-guard/issues/279)) ([dc187b3](https://github.com/mikomiel/merge-guard/commit/dc187b32a898d3e2ef3509af1bb1a0eec16363fc)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* note the CI run of a recorded batch in the rehearsal ([#273](https://github.com/mikomiel/merge-guard/issues/273)) ([cb96257](https://github.com/mikomiel/merge-guard/commit/cb96257542ee9a0191679e29eeaf388e5ea5fb87)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* open a batch of ready pull requests in the rehearsal ([#281](https://github.com/mikomiel/merge-guard/issues/281)) ([72bedeb](https://github.com/mikomiel/merge-guard/commit/72bedebdbd0579ede61b6231f097b664b426c099)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* park what a label holds in the rehearsal of the queue ([#260](https://github.com/mikomiel/merge-guard/issues/260)) ([3968931](https://github.com/mikomiel/merge-guard/commit/39689311cc966b80d4ad7786c0349ea66d1bbfd4)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* read the priorities, holds and order of a merge queue ([#250](https://github.com/mikomiel/merge-guard/issues/250)) ([da3d69c](https://github.com/mikomiel/merge-guard/commit/da3d69c530ca647359abab91029aeff70b35fd29)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* refresh a stale pull request ahead of its review in the rehearsal of the queue ([#287](https://github.com/mikomiel/merge-guard/issues/287)) ([d9b2adc](https://github.com/mikomiel/merge-guard/commit/d9b2adc0f5fa30b86bbbec04f21303b6b9ef9343)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* refresh the active pull request in the rehearsal of the queue ([#272](https://github.com/mikomiel/merge-guard/issues/272)) ([d901431](https://github.com/mikomiel/merge-guard/commit/d9014315145364035dbf4b42584ebf8e5c3aec5d)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* rehearse the first step of a merge queue ([#254](https://github.com/mikomiel/merge-guard/issues/254)) ([da75d9a](https://github.com/mikomiel/merge-guard/commit/da75d9ae8816d2a42a30106827855d3688870e6b)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* renew the outdated claim of a pull request that waits ([#289](https://github.com/mikomiel/merge-guard/issues/289)) ([3283d2f](https://github.com/mikomiel/merge-guard/commit/3283d2ffb519c9b29734015a85fc67bb827d21ae)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* run the groups of a failed batch in the rehearsal ([#282](https://github.com/mikomiel/merge-guard/issues/282)) ([f12fd1f](https://github.com/mikomiel/merge-guard/commit/f12fd1ff289b0015d2431e9b9284b9a03a52b3cd)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* say what the CI evidence of a pull request permits ([#251](https://github.com/mikomiel/merge-guard/issues/251)) ([6b82270](https://github.com/mikomiel/merge-guard/commit/6b822704ade9990547ed49fa7c6bbf7b142ffeaf)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* say why a merge queue parks a pull request and what ends it ([#252](https://github.com/mikomiel/merge-guard/issues/252)) ([3a153f6](https://github.com/mikomiel/merge-guard/commit/3a153f6040b5dd6323efcd71642886ef2286440d)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* scan for a batch in the rehearsal of the queue ([#276](https://github.com/mikomiel/merge-guard/issues/276)) ([011e1af](https://github.com/mikomiel/merge-guard/commit/011e1afd067ab2f05214d1e0742c41b0cb3e7de8)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* show the queue status of each pull request in the rehearsal ([#262](https://github.com/mikomiel/merge-guard/issues/262)) ([1416db0](https://github.com/mikomiel/merge-guard/commit/1416db0502dd821899b5703101f20e63ce558321)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* show which pull request can get a review before its turn ([#286](https://github.com/mikomiel/merge-guard/issues/286)) ([938525e](https://github.com/mikomiel/merge-guard/commit/938525eba0480bd765ed99166064475dd5bc9a4b)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* split a failed batch in the rehearsal of the queue ([#280](https://github.com/mikomiel/merge-guard/issues/280)) ([5634b26](https://github.com/mikomiel/merge-guard/commit/5634b267712f0a4d8dd2ee1301f42813c39d7bab)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)
* try a batch before the mark in the rehearsal of the queue ([#283](https://github.com/mikomiel/merge-guard/issues/283)) ([94ae2aa](https://github.com/mikomiel/merge-guard/commit/94ae2aae0606dbd838f2c18f82bdd3ea68be7e82)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)


### Bug Fixes

* accept an explicit merge request for a base branch that is not main ([#255](https://github.com/mikomiel/merge-guard/issues/255)) ([551b9df](https://github.com/mikomiel/merge-guard/commit/551b9df35bfd1a9fdef9fd9a67a9ae1cb3711dd7)), refs [#225](https://github.com/mikomiel/merge-guard/issues/225)
* **cli:** accept policy files starting with a UTF-8 BOM ([#211](https://github.com/mikomiel/merge-guard/issues/211)) ([222aa53](https://github.com/mikomiel/merge-guard/commit/222aa536065a3cdd2c1b072153960ac85dc28a5e)), refs [#204](https://github.com/mikomiel/merge-guard/issues/204)
* **cli:** group not_checked checks by reason in doctor --text ([#218](https://github.com/mikomiel/merge-guard/issues/218)) ([752cb87](https://github.com/mikomiel/merge-guard/commit/752cb879a4050cea0a7eeec3777ee047096b16c4)), refs [#205](https://github.com/mikomiel/merge-guard/issues/205)
* end the scan of the history when Git gives a short object ([#264](https://github.com/mikomiel/merge-guard/issues/264)) ([a622b11](https://github.com/mikomiel/merge-guard/commit/a622b117bc4d2ea224688d039396ee86557a442d))
* give each call of release-finalize a time and size limit ([#256](https://github.com/mikomiel/merge-guard/issues/256)) ([fbb2d73](https://github.com/mikomiel/merge-guard/commit/fbb2d7315b3fa008879edf114afe4594f6a28f56)), refs [#228](https://github.com/mikomiel/merge-guard/issues/228)
* refuse a GitHub answer above 128 MiB in release-finalize ([#261](https://github.com/mikomiel/merge-guard/issues/261)) ([a00e2e4](https://github.com/mikomiel/merge-guard/commit/a00e2e4206278edb79f184934d9e1e1c65ccc1c4))
* stop the queue on a stop code of a rerun or of the read after a refresh ([#288](https://github.com/mikomiel/merge-guard/issues/288)) ([39c4b71](https://github.com/mikomiel/merge-guard/commit/39c4b71de9e2cbd2ea71178a29402869d1fc87d2)), refs [#99](https://github.com/mikomiel/merge-guard/issues/99)


### Performance

* read all blobs of the shared scan with one Git process ([#263](https://github.com/mikomiel/merge-guard/issues/263)) ([94aa426](https://github.com/mikomiel/merge-guard/commit/94aa426d706e594340bf821700abbca23757366e)), refs [#229](https://github.com/mikomiel/merge-guard/issues/229)
* read the Forgejo jobs of a commit once for one decision ([#258](https://github.com/mikomiel/merge-guard/issues/258)) ([69fd2bd](https://github.com/mikomiel/merge-guard/commit/69fd2bdd8c9b2c98ceaeea24b7b45dd5a726b5db)), refs [#231](https://github.com/mikomiel/merge-guard/issues/231)
* read the Git history once in the local content scan ([#257](https://github.com/mikomiel/merge-guard/issues/257)) ([5dd4a00](https://github.com/mikomiel/merge-guard/commit/5dd4a001055d8556401922ff36fdc859e4f018ba)), refs [#229](https://github.com/mikomiel/merge-guard/issues/229)

## [0.20.0](https://github.com/mikomiel/merge-guard/compare/v0.19.0...v0.20.0) (2026-12-26)


### Features

* let other repositories call the fork scan ([#242](https://github.com/mikomiel/merge-guard/issues/242)) ([edf42b2](https://github.com/mikomiel/merge-guard/commit/edf42b2799017a13e1487cf38673111fe2e4891a)), refs [#237](https://github.com/mikomiel/merge-guard/issues/237)
* review the dependencies of pull requests from forks before their CI is approved ([#238](https://github.com/mikomiel/merge-guard/issues/238)) ([1324d13](https://github.com/mikomiel/merge-guard/commit/1324d132d5f6a9f73b2929aef06bd24ee08b9e72)), refs [#237](https://github.com/mikomiel/merge-guard/issues/237)
* run CodeQL on fork pull requests before their CI is approved ([#241](https://github.com/mikomiel/merge-guard/issues/241)) ([d4d7bbe](https://github.com/mikomiel/merge-guard/commit/d4d7bbe16657a00d33e11470753282cedf67eaf0)), refs [#237](https://github.com/mikomiel/merge-guard/issues/237)
* scan the new commits of a fork pull request for secrets ([#240](https://github.com/mikomiel/merge-guard/issues/240)) ([055495d](https://github.com/mikomiel/merge-guard/commit/055495dd87a42bcb70810a3dabee86e81c005523)), refs [#237](https://github.com/mikomiel/merge-guard/issues/237)


### Bug Fixes

* **cli:** fail cleanly with Python 3.11+ message on older Python ([#214](https://github.com/mikomiel/merge-guard/issues/214)) ([44144c5](https://github.com/mikomiel/merge-guard/commit/44144c5d6e7e3019765eb76f86155cd6e76c0039)), refs [#201](https://github.com/mikomiel/merge-guard/issues/201)
* **cli:** report failing trusted_context check label on --apply refusal ([#233](https://github.com/mikomiel/merge-guard/issues/233)) ([0779cd9](https://github.com/mikomiel/merge-guard/commit/0779cd9e29c686128ddae23adc0d263a4eb3aaf3)), refs [#221](https://github.com/mikomiel/merge-guard/issues/221)
* **evidence:** reject boolean run IDs and filter foreign run_id rows ([#232](https://github.com/mikomiel/merge-guard/issues/232)) ([9f726f3](https://github.com/mikomiel/merge-guard/commit/9f726f3941cbcb5ea6b8919f768f4ec0d3f709b7))
* judge only the CodeQL findings that touch a changed line ([#243](https://github.com/mikomiel/merge-guard/issues/243)) ([3400652](https://github.com/mikomiel/merge-guard/commit/3400652be854df7299eec13d2e941753c858d34c)), refs [#237](https://github.com/mikomiel/merge-guard/issues/237)

## [0.19.0](https://github.com/mikomiel/merge-guard/compare/v0.18.0...v0.19.0) (2026-12-26)


### ⚠ BREAKING CHANGES

* the gate no longer merges an approved pull request from a fork. A person merges it. A forge adapter of your own must return head.repo.full_name in the record of a pull request.

### Features

* **actions:** add go-check and release-go ([#235](https://github.com/mikomiel/merge-guard/issues/235)) ([3e031d4](https://github.com/mikomiel/merge-guard/commit/3e031d464fdf07864b9c9b696ad8a18d9330d5d3))
* leave pull requests from forks for a person to merge ([#219](https://github.com/mikomiel/merge-guard/issues/219)) ([10c8cd4](https://github.com/mikomiel/merge-guard/commit/10c8cd49771f6257f324ecd17c0e9cec2a6981bf))
* **operations:** define how a merge executor reaches the gate ([#199](https://github.com/mikomiel/merge-guard/issues/199)) ([7611e84](https://github.com/mikomiel/merge-guard/commit/7611e8478e712acc19ea8400b7ee8055ea0a6276))


### Bug Fixes

* **cli:** escape unencodable characters in text output ([#212](https://github.com/mikomiel/merge-guard/issues/212)) ([4c55d66](https://github.com/mikomiel/merge-guard/commit/4c55d66add915fccc5666da9d8e2eefd9f33833f)), refs [#203](https://github.com/mikomiel/merge-guard/issues/203)
* **release:** write the manifest with LF line endings on Windows ([#236](https://github.com/mikomiel/merge-guard/issues/236)) ([91ae5bc](https://github.com/mikomiel/merge-guard/commit/91ae5bca74e476327b7390dfea1a2b07e0eb5418))

## [0.18.0](https://github.com/mikomiel/merge-guard/compare/v0.17.0...v0.18.0) (2026-12-25)


### Features

* **ci:** apply the rules of blob-config to commit metadata too ([#198](https://github.com/mikomiel/merge-guard/issues/198)) ([b15b350](https://github.com/mikomiel/merge-guard/commit/b15b35005f187e78a0d3b58873bc6f0dc402ffb2))


### Bug Fixes

* **scan:** report an unreadable private rules file as a setup error ([#196](https://github.com/mikomiel/merge-guard/issues/196)) ([707d118](https://github.com/mikomiel/merge-guard/commit/707d1186d2167b2e4ad75cdc3e4c45277ad9077d))

## [0.17.0](https://github.com/mikomiel/merge-guard/compare/v0.16.0...v0.17.0) (2026-12-25)


### Features

* check identifiers without a copy of the script ([#193](https://github.com/mikomiel/merge-guard/issues/193)) ([57fa243](https://github.com/mikomiel/merge-guard/commit/57fa243614982178f3afd98c35e7cd05724213f2))

## [0.16.0](https://github.com/mikomiel/merge-guard/compare/v0.15.0...v0.16.0) (2026-12-24)


### ⚠ BREAKING CHANGES

* **policy:** an approval of an earlier head with an identical patch does not count, and `carry_unchanged_diff` is `false` when the policy leaves it out.

### Features

* **policy:** stop keeping an approval for an identical patch ([#189](https://github.com/mikomiel/merge-guard/issues/189)) ([c5f65aa](https://github.com/mikomiel/merge-guard/commit/c5f65aad359450cdcf0eb403fcfd8accdd1ed255))

## [0.15.0](https://github.com/mikomiel/merge-guard/compare/v0.14.0...v0.15.0) (2026-12-24)


### Features

* let doctor report a workflow that keeps failing ([#187](https://github.com/mikomiel/merge-guard/issues/187)) ([462d345](https://github.com/mikomiel/merge-guard/commit/462d345477bfc63afbf97683b9e01d5202831e9e))
* name linked issues that a merge can leave open ([#184](https://github.com/mikomiel/merge-guard/issues/184)) ([1a1c4ca](https://github.com/mikomiel/merge-guard/commit/1a1c4caaaa07a812ceaa33722a1ade3a8ac5c698))
* prove from the commits what a review and a CI run cover ([#185](https://github.com/mikomiel/merge-guard/issues/185)) ([0461c9d](https://github.com/mikomiel/merge-guard/commit/0461c9dbffdfe6127ba593ef1394fcdb7b9d4a0d))
* say what a CI evidence record permits ([#183](https://github.com/mikomiel/merge-guard/issues/183)) ([19efece](https://github.com/mikomiel/merge-guard/commit/19efece0ac7a00c86ab7a0a06377b0bd645f4c35))

## [0.14.0](https://github.com/mikomiel/merge-guard/compare/v0.13.0...v0.14.0) (2026-12-24)


### Features

* choose the CI run to judge and explain its evidence ([#178](https://github.com/mikomiel/merge-guard/issues/178)) ([e857f70](https://github.com/mikomiel/merge-guard/commit/e857f70d2e97e4256e66566a8825d7c6bd195b4f))

## [0.13.0](https://github.com/mikomiel/merge-guard/compare/v0.12.0...v0.13.0) (2026-12-23)


### Features

* **explain:** name the checks that block ([#172](https://github.com/mikomiel/merge-guard/issues/172)) ([8ffbd34](https://github.com/mikomiel/merge-guard/commit/8ffbd348431cd86c84e48bee362bf58325bd39b2)), refs [#171](https://github.com/mikomiel/merge-guard/issues/171)

## [0.12.0](https://github.com/mikomiel/merge-guard/compare/v0.11.0...v0.12.0) (2026-12-23)


### Features

* **doctor:** check the merge method of the policy ([#170](https://github.com/mikomiel/merge-guard/issues/170)) ([e476de3](https://github.com/mikomiel/merge-guard/commit/e476de3751194ae9484bcd22ae69e9d3a36f2b46)), refs [#167](https://github.com/mikomiel/merge-guard/issues/167)
* **policy:** let a repository choose a merge commit ([#168](https://github.com/mikomiel/merge-guard/issues/168)) ([340d157](https://github.com/mikomiel/merge-guard/commit/340d15778f02aca19b4871797ea3134fa45013de)), refs [#167](https://github.com/mikomiel/merge-guard/issues/167)

## [0.11.0](https://github.com/mikomiel/merge-guard/compare/v0.10.0...v0.11.0) (2026-12-23)


### Features

* **action:** write the result of a run to the job summary ([#163](https://github.com/mikomiel/merge-guard/issues/163)) ([173107c](https://github.com/mikomiel/merge-guard/commit/173107c55b88ca9ef6d835244678a8a1b097c278)), refs [#154](https://github.com/mikomiel/merge-guard/issues/154)
* **doctor:** check merge methods and bypass lists of rulesets ([#161](https://github.com/mikomiel/merge-guard/issues/161)) ([121378d](https://github.com/mikomiel/merge-guard/commit/121378d3a6340735e4fa6e618c18a78efee9daf9)), refs [#155](https://github.com/mikomiel/merge-guard/issues/155)
* name the cause and the next step in each refusal ([#160](https://github.com/mikomiel/merge-guard/issues/160)) ([7ca242c](https://github.com/mikomiel/merge-guard/commit/7ca242c0e65fbea411803278b8ef722b48fa4264)), refs [#154](https://github.com/mikomiel/merge-guard/issues/154)


### Bug Fixes

* **merge:** check the base branch just before and after a merge ([#156](https://github.com/mikomiel/merge-guard/issues/156)) ([31f433e](https://github.com/mikomiel/merge-guard/commit/31f433e0c8c4d9197df8b04ea2e7c05d1511a6b4))
* read a paged Forgejo timeline and prove it complete ([#157](https://github.com/mikomiel/merge-guard/issues/157)) ([989996d](https://github.com/mikomiel/merge-guard/commit/989996dd6bc965ddbd696e7d497734c0fe38d003)), refs [#146](https://github.com/mikomiel/merge-guard/issues/146)
* refuse malformed forge answers with a documented code ([#159](https://github.com/mikomiel/merge-guard/issues/159)) ([e050823](https://github.com/mikomiel/merge-guard/commit/e050823a78877208348fd8df3bf556f8443cae8b))

## [0.10.0](https://github.com/mikomiel/merge-guard/compare/v0.9.0...v0.10.0) (2026-12-23)


### Features

* **release:** accept a wheel for each platform on PyPI ([#151](https://github.com/mikomiel/merge-guard/issues/151)) ([993ac53](https://github.com/mikomiel/merge-guard/commit/993ac531f8c763ddd0659d9c0b8ae88a03fb5be8))

## [0.9.0](https://github.com/mikomiel/merge-guard/compare/v0.8.0...v0.9.0) (2026-12-23)


### Features

* **doctor:** check name, squash merging and protection bypass ([#145](https://github.com/mikomiel/merge-guard/issues/145)) ([aefed94](https://github.com/mikomiel/merge-guard/commit/aefed949288503202c1d917d04a725b97ca2c0aa))


### Bug Fixes

* **actions:** refuse two release artifacts with the same file name ([#141](https://github.com/mikomiel/merge-guard/issues/141)) ([5b2ece0](https://github.com/mikomiel/merge-guard/commit/5b2ece0388e72377a050e359971b75a703ee1a25))
* **classifier:** read and write paths as UTF-8 bytes in every locale ([#142](https://github.com/mikomiel/merge-guard/issues/142)) ([d9349d5](https://github.com/mikomiel/merge-guard/commit/d9349d5550f475086192540afab4bdde3c225f83))
* **github:** keep long lists and managed-user logins readable ([#144](https://github.com/mikomiel/merge-guard/issues/144)) ([8fc6540](https://github.com/mikomiel/merge-guard/commit/8fc6540b4741619906f2744b19e6917fc7f23fa8))
* **policy:** count an approval only after the last base change ([#139](https://github.com/mikomiel/merge-guard/issues/139)) ([5f77f1d](https://github.com/mikomiel/merge-guard/commit/5f77f1d53ec58d4937ad69b34d7248438c346c91))
* **policy:** count every job of one name in a workflow run ([#143](https://github.com/mikomiel/merge-guard/issues/143)) ([0a74e6a](https://github.com/mikomiel/merge-guard/commit/0a74e6a5bda05a374835d650f3b792c1b4c436ec))

## [0.8.0](https://github.com/mikomiel/merge-guard/compare/v0.7.0...v0.8.0) (2026-12-22)


### ⚠ BREAKING CHANGES

* **cli:** a refusal now prints a JSON object on stdout, so a caller that takes an empty stdout as a refusal must read the exit code.
* **engine:** the text of a squash commit no longer comes from the repository settings or from the messages of the commits on the branch. Write each footer that the commit needs in the description of the pull request. Co-author lines are left out.

### Features

* **cli:** check the repository settings that the gate needs ([#128](https://github.com/mikomiel/merge-guard/issues/128)) ([59a3bc4](https://github.com/mikomiel/merge-guard/commit/59a3bc425b8817059324b1de86a9f5bf3102619d)), refs [#101](https://github.com/mikomiel/merge-guard/issues/101)
* **cli:** print a JSON object for each refusal ([#134](https://github.com/mikomiel/merge-guard/issues/134)) ([e1326be](https://github.com/mikomiel/merge-guard/commit/e1326be5c810dbaa4eaff0ad995ebc960b308ec3)), refs [#101](https://github.com/mikomiel/merge-guard/issues/101)
* **doctor:** check the workflows and the pins of the action ([#132](https://github.com/mikomiel/merge-guard/issues/132)) ([c3c94c8](https://github.com/mikomiel/merge-guard/commit/c3c94c84115046de70f455fac18ae725b315775b)), refs [#101](https://github.com/mikomiel/merge-guard/issues/101)
* **engine:** write the squash commit from the pull request ([#133](https://github.com/mikomiel/merge-guard/issues/133)) ([04c63de](https://github.com/mikomiel/merge-guard/commit/04c63de8b5eabc047683037c0e512c7b789beeb8)), refs [#130](https://github.com/mikomiel/merge-guard/issues/130)
* **merge:** decide every open pull request in a dry run ([#135](https://github.com/mikomiel/merge-guard/issues/135)) ([9f42740](https://github.com/mikomiel/merge-guard/commit/9f42740c7889f4392d4d8dccb022c0966999839c)), refs [#101](https://github.com/mikomiel/merge-guard/issues/101)


### Bug Fixes

* **engine:** check the number in a pull request answer ([#129](https://github.com/mikomiel/merge-guard/issues/129)) ([c8719e7](https://github.com/mikomiel/merge-guard/commit/c8719e7906ee72088e9d4bb5483601a702425ff8))

## [0.7.0](https://github.com/mikomiel/merge-guard/compare/v0.6.0...v0.7.0) (2026-12-22)


### Features

* **cli:** explain why a pull request does not merge ([#127](https://github.com/mikomiel/merge-guard/issues/127)) ([b1f4f9b](https://github.com/mikomiel/merge-guard/commit/b1f4f9b633dd7a4b2166a33a41cdd203d496deac)), refs [#101](https://github.com/mikomiel/merge-guard/issues/101)
* **cli:** show which pull requests could land as one batch ([#122](https://github.com/mikomiel/merge-guard/issues/122)) ([d69b295](https://github.com/mikomiel/merge-guard/commit/d69b2958c0aa1371d97ae88bc3ae95bd8c00fbd9)), refs [#102](https://github.com/mikomiel/merge-guard/issues/102)

## [0.6.0](https://github.com/mikomiel/merge-guard/compare/v0.5.0...v0.6.0) (2026-12-22)


### ⚠ BREAKING CHANGES

* **actions:** `release-finalize` refuses a `files` value that is not exactly `true` or `false`. A value such as `True` was accepted before. Write `"true"` or `"false"`.
* **ci:** the reusable public-content workflow also scans file names and the name, tagger and message of every fetched tag, and passes the tag data to identifier-script. Before you raise the pin, check the file names in your history and your existing tags with your own rules.
* a policy file whose [paths].ordinary holds a `*` before a trailing `/**`, for example `docs/*/**`, is refused with policy_ordinary_paths_invalid, exit 2. Name each directory instead.
* **classifier:** a quoted path and a rule file with a never-matching entry were accepted before and are refused now.
* **policy:** a policy file whose [paths].ordinary holds `**` anywhere but as a trailing `/**` is refused with policy_ordinary_paths_invalid, exit 2. Write `DIR/**` for everything under DIR, or `*` for a part of one path segment.

### Features

* **batch:** plan a batch of pull requests and prove its tree ([#114](https://github.com/mikomiel/merge-guard/issues/114)) ([e91b85d](https://github.com/mikomiel/merge-guard/commit/e91b85ddcce9dea61fcc8cd9e663cf880de39975)), closes [#102](https://github.com/mikomiel/merge-guard/issues/102)
* **engine:** say why a request failed and why a pull request is not clean ([#119](https://github.com/mikomiel/merge-guard/issues/119)) ([6e77bc3](https://github.com/mikomiel/merge-guard/commit/6e77bc3592c57d8d7c1f6ed567eba385f42a0694)), closes [#100](https://github.com/mikomiel/merge-guard/issues/100)


### Bug Fixes

* **actions:** refuse a taken image tag, an unknown `files` value and an unknown uv ([#111](https://github.com/mikomiel/merge-guard/issues/111)) ([bbea92c](https://github.com/mikomiel/merge-guard/commit/bbea92c03ab4e22ab130ab81657db98041db6373))
* **actions:** upload the Python package before its code runs ([#109](https://github.com/mikomiel/merge-guard/issues/109)) ([0709ff3](https://github.com/mikomiel/merge-guard/commit/0709ff326cdcf46f2bc342fea2a07fcb2a79bf8e))
* **ci:** make content scans independent of input shape and checkout settings ([#104](https://github.com/mikomiel/merge-guard/issues/104)) ([2f5054a](https://github.com/mikomiel/merge-guard/commit/2f5054a8314e77656ba7321b0cd351b7342db31f))
* **ci:** scan tag names, tag messages and file names with one shared script ([#115](https://github.com/mikomiel/merge-guard/issues/115)) ([08f166e](https://github.com/mikomiel/merge-guard/commit/08f166e9c1b3164907d3a2463089a86d6c04aa43))
* **classifier:** refuse input the rules cannot read ([#106](https://github.com/mikomiel/merge-guard/issues/106)) ([67d5c52](https://github.com/mikomiel/merge-guard/commit/67d5c5212cc3f4e2153ca96a9fa5a1733c3e0e69))
* **engine:** keep a pull request failure on that pull request ([#108](https://github.com/mikomiel/merge-guard/issues/108)) ([cd218c0](https://github.com/mikomiel/merge-guard/commit/cd218c0d4715000f46bf9f4dca281b25063b8b9c))
* **engine:** merge the oldest pull request first and report every merge ([#113](https://github.com/mikomiel/merge-guard/issues/113)) ([db583c5](https://github.com/mikomiel/merge-guard/commit/db583c594869d8bff7d556be05359376006c5493)), closes [#100](https://github.com/mikomiel/merge-guard/issues/100)
* evaluate same-named checks of different workflows separately ([#116](https://github.com/mikomiel/merge-guard/issues/116)) ([2f4059e](https://github.com/mikomiel/merge-guard/commit/2f4059e1de801322ee00f66ac54bb84abc4dbbfc))
* **policy:** refuse an ordinary path pattern with an unsupported `**` ([#105](https://github.com/mikomiel/merge-guard/issues/105)) ([fe18165](https://github.com/mikomiel/merge-guard/commit/fe18165c9eb58ff84705ed6ce191b42788239732))

## [0.5.0](https://github.com/mikomiel/merge-guard/compare/v0.4.0...v0.5.0) (2026-12-22)


### ⚠ BREAKING CHANGES

* **policy:** the frozen policy schema accepts a new field. Upgrade the pinned engine before writing the key in a consumer.
* **merge:** accept one App request for an exact base and head ([#86](https://github.com/mikomiel/merge-guard/issues/86))
* **classifier:** a call that gives no rule set is refused (exit 2 on the command line, RulesRequired in process) instead of being classified against the old built-in layout. A caller that passes the vendored scripts/reference-rules.toml explicitly gets the example layout's classes. The rule ids C1-ANSIBLE-RUNTIME and C1-NETWORK-PVE are C1-AUTOMATION-RUNTIME and C1-NETWORK-HYPERVISOR in the example. To keep the old result, land a copy of the v0.4.0 reference-rules.toml outside the vendor root before the bump and pass it with --rules FILE or rules=.

### Features

* **actions:** check a release tag and publish its draft ([#94](https://github.com/mikomiel/merge-guard/issues/94)) ([a010588](https://github.com/mikomiel/merge-guard/commit/a01058819685d9785692920439968f67d3ec4ddc)), closes [#92](https://github.com/mikomiel/merge-guard/issues/92)
* **actions:** publish an attested image for a release ([#95](https://github.com/mikomiel/merge-guard/issues/95)) ([7330633](https://github.com/mikomiel/merge-guard/commit/73306332a570ca97a547014ea3cfb29435e7c1e0)), closes [#92](https://github.com/mikomiel/merge-guard/issues/92)
* **actions:** release a Python package and the files of a run ([#96](https://github.com/mikomiel/merge-guard/issues/96)) ([c87e1ff](https://github.com/mikomiel/merge-guard/commit/c87e1ff4d652801907d5edacd95e902907d18604)), closes [#92](https://github.com/mikomiel/merge-guard/issues/92)
* **ci:** share read-only public content and dependency checks ([#90](https://github.com/mikomiel/merge-guard/issues/90)) ([4426a3c](https://github.com/mikomiel/merge-guard/commit/4426a3c2432c921b988627558fd52873ac927329))
* **merge:** accept one App request for an exact base and head ([#86](https://github.com/mikomiel/merge-guard/issues/86)) ([0d50e3c](https://github.com/mikomiel/merge-guard/commit/0d50e3c6952a13e235262049c573b2bb09ac7dca))
* **policy:** support approval by the configured GitHub App only ([#91](https://github.com/mikomiel/merge-guard/issues/91)) ([964bf52](https://github.com/mikomiel/merge-guard/commit/964bf52c2176587ad8f1dacbb8374151e610cb2a))


### Bug Fixes

* **ci:** wake the trusted publisher from the review relay ([#89](https://github.com/mikomiel/merge-guard/issues/89)) ([ebcbb1c](https://github.com/mikomiel/merge-guard/commit/ebcbb1cbb53f7cffa27d5fe02c5eb716635dcfc7)), closes [#87](https://github.com/mikomiel/merge-guard/issues/87)
* **classifier:** require a rule set and ship an example layout ([#79](https://github.com/mikomiel/merge-guard/issues/79)) ([cd7b34f](https://github.com/mikomiel/merge-guard/commit/cd7b34f8a6885cce515f866acbe55a05704197dd))

## [0.4.0](https://github.com/mikomiel/merge-guard/compare/v0.3.0...v0.4.0) (2026-11-18)


### Features

* **review:** require an unedited Reviewed-Head line on approvals ([#70](https://github.com/mikomiel/merge-guard/issues/70)) ([eb923c9](https://github.com/mikomiel/merge-guard/commit/eb923c9caaeae404c3449eae7ddbe929222bec24))

## [0.3.0](https://github.com/mikomiel/merge-guard/compare/v0.2.1...v0.3.0) (2026-11-17)


### Features

* **release:** cover the merge_guard package in the release closure ([#67](https://github.com/mikomiel/merge-guard/issues/67)) ([2a92e75](https://github.com/mikomiel/merge-guard/commit/2a92e75a54a22f876cd1c6ca3dc44040c8b5ff44))

## [0.2.1](https://github.com/mikomiel/merge-guard/compare/v0.2.0...v0.2.1) (2026-11-16)


### Bug Fixes

* **engine:** close the issues the forge says a merge closes ([#63](https://github.com/mikomiel/merge-guard/issues/63)) ([699dbac](https://github.com/mikomiel/merge-guard/commit/699dbacc4964f8c603e0b32f5c3a4498c3079aed)), closes [#62](https://github.com/mikomiel/merge-guard/issues/62)

## [0.2.0](https://github.com/mikomiel/merge-guard/compare/v0.1.0...v0.2.0) (2026-11-16)


### ⚠ BREAKING CHANGES

* **forge:** a CLI run whose policy names no forge now exits 2 with policy_forge_missing; add repository.forge = "github" or pass --forge.

### Features

* **action:** publish whether a merge run landed a pull request ([#44](https://github.com/mikomiel/merge-guard/issues/44)) ([f9cf588](https://github.com/mikomiel/merge-guard/commit/f9cf58894bfcf417a39af5fd88b1ff349072d9b5)), closes [#43](https://github.com/mikomiel/merge-guard/issues/43)
* **classifier:** read the rules from a validated data file ([#11](https://github.com/mikomiel/merge-guard/issues/11)) ([#40](https://github.com/mikomiel/merge-guard/issues/40)) ([1b1a5d1](https://github.com/mikomiel/merge-guard/commit/1b1a5d1ee8d62dde02902033860d6d31c639ddc5))
* **forge:** put the forge behind one port with GitHub and Forgejo adapters ([#34](https://github.com/mikomiel/merge-guard/issues/34)) ([#47](https://github.com/mikomiel/merge-guard/issues/47)) ([71647ea](https://github.com/mikomiel/merge-guard/commit/71647ea18867baba7638ce195f339aa005f490d3))


### Bug Fixes

* **action:** pass inputs through the environment, not the shell source ([#42](https://github.com/mikomiel/merge-guard/issues/42)) ([3c863f1](https://github.com/mikomiel/merge-guard/commit/3c863f161db13cf91e8135279ce175a37f175444))
* name a required check that has no run ([#14](https://github.com/mikomiel/merge-guard/issues/14)) ([#39](https://github.com/mikomiel/merge-guard/issues/39)) ([d623857](https://github.com/mikomiel/merge-guard/commit/d623857b0fe6be5d312f97560c0eac98c0d0880d))

## [0.1.0](https://github.com/mikomiel/merge-guard/compare/v0.0.2...v0.1.0) (2026-11-14)


### Features

* package the engine and freeze the command line ([#30](https://github.com/mikomiel/merge-guard/issues/30)) ([ed13382](https://github.com/mikomiel/merge-guard/commit/ed1338274a280aa95ca515474a54597d8adc5943))
* **release:** adopt Release Please for the version, changelog and tag ([#32](https://github.com/mikomiel/merge-guard/issues/32)) ([c650ce3](https://github.com/mikomiel/merge-guard/commit/c650ce37c7b6e58709d0bfe0fe7bffce8b7bdc56))
* **release:** own the closure in a checked manifest ([#31](https://github.com/mikomiel/merge-guard/issues/31)) ([b0bb53b](https://github.com/mikomiel/merge-guard/commit/b0bb53bc624615e412db6c49c35a4f4951895929))
