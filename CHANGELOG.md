# CHANGELOG

<!-- version list -->

## v0.603.0 (2027-01-02)

### Features

- **datagen**: Integrate 8 credited PoBI generator families as v20.2.0 MINOR
  ([#4094](https://github.com/ditto-assistant/ditto-subnet/pull/4094),
  [`d87e889`](https://github.com/ditto-assistant/ditto-subnet/commit/d87e88996b1af6f6ddb77d37df85e50f0bbd2bf7))


## v0.602.1 (2027-01-02)

### Bug Fixes

- **scorer**: Price cancelled and in-flight chat and embedding calls from v20
  ([#4096](https://github.com/ditto-assistant/ditto-subnet/pull/4096),
  [`2adef38`](https://github.com/ditto-assistant/ditto-subnet/commit/2adef38d65e7f3df6f1983e978eea63bfa4bedd5))

### Chores

- **merge-queue**: Enable alembic sequence and fix lease cancel flake
  ([#4097](https://github.com/ditto-assistant/ditto-subnet/pull/4097),
  [`0c7ed80`](https://github.com/ditto-assistant/ditto-subnet/commit/0c7ed80c0b024bc96cedc0b7559edd30bf80cefb))


## v0.602.0 (2027-01-02)

### Chores

- **merge-queue**: Enable Ditto Merge Queue [DITTO-5169]
  ([#4095](https://github.com/ditto-assistant/ditto-subnet/pull/4095),
  [`e621b65`](https://github.com/ditto-assistant/ditto-subnet/commit/e621b658cb975da8a3ffa9adcc12506049d0cbba))

### Features

- **platform**: Add automated >48h SLA upload-credit policy
  ([#4093](https://github.com/ditto-assistant/ditto-subnet/pull/4093),
  [`c2019fd`](https://github.com/ditto-assistant/ditto-subnet/commit/c2019fd14b1f168e330579fa819b0cc24d483548))


## v0.601.1 (2027-01-01)

### Bug Fixes

- **platform**: Enforce disable_dueling_seasons on rotation and backfill
  ([#4092](https://github.com/ditto-assistant/ditto-subnet/pull/4092),
  [`b676fc1`](https://github.com/ditto-assistant/ditto-subnet/commit/b676fc15aa56549b11384ff0c4ea8efa2614e89b))


## v0.601.0 (2026-12-31)

### Chores

- **deps**: Bump backroom js-yaml to 4.3.3 and ws to 8.23.4 [DITTO-5030]
  ([#4077](https://github.com/ditto-assistant/ditto-subnet/pull/4077),
  [`243cc17`](https://github.com/ditto-assistant/ditto-subnet/commit/243cc1748443af1e9b9a98c6537b16a67694fa34))

### Features

- **infra**: Rename fast-executor served model to ditto/ditto-1-9b
  ([#4078](https://github.com/ditto-assistant/ditto-subnet/pull/4078),
  [`b6405cc`](https://github.com/ditto-assistant/ditto-subnet/commit/b6405ccec56ddf28e4d1e80aa792b1d4d43deb93))


## v0.600.4 (2026-12-30)

### Bug Fixes

- **cathedral**: Verifier exec_start/delete, cap align, lease requeue
  ([#4076](https://github.com/ditto-assistant/ditto-subnet/pull/4076),
  [`e9a97ac`](https://github.com/ditto-assistant/ditto-subnet/commit/e9a97acb794de5bbe5195fdff83350c3f2dd25e8))

### Chores

- **cathedral**: Switch to cathedral.computer, raise cap, Turin SNP
  ([#4074](https://github.com/ditto-assistant/ditto-subnet/pull/4074),
  [`e38f8e4`](https://github.com/ditto-assistant/ditto-subnet/commit/e38f8e4b0baba75074429293c42c95b0c1e2f64c))


## v0.600.3 (2026-12-30)

### Bug Fixes

- **screener**: Tighten Cathedral receipt guards and add disk_gib option
  ([#4075](https://github.com/ditto-assistant/ditto-subnet/pull/4075),
  [`8c584d6`](https://github.com/ditto-assistant/ditto-subnet/commit/8c584d6200973f09a8a238316c29d931e89ef06c))


## v0.600.2 (2026-12-30)

### Bug Fixes

- **cathedral-eval**: Use decimal mode 384, retry execs, polish worker
  ([#4073](https://github.com/ditto-assistant/ditto-subnet/pull/4073),
  [`6206ec3`](https://github.com/ditto-assistant/ditto-subnet/commit/6206ec3f0dd7c3b347f4854104d6ef40927fa40b))

### Chores

- **deps**: Upgrade starter-kit to axum 0.8, rand 0.10, ndarray 0.17, tokenizers 0.23
  ([#4070](https://github.com/ditto-assistant/ditto-subnet/pull/4070),
  [`b0d5468`](https://github.com/ditto-assistant/ditto-subnet/commit/b0d5468d5cb6bf1d7b95fced14f97b3c89641877))


## v0.600.1 (2026-12-30)

### Bug Fixes

- **dittobench**: Resolve coding-rust /opt/rustc symlink from rustc sysroot
  ([#4069](https://github.com/ditto-assistant/ditto-subnet/pull/4069),
  [`154e65f`](https://github.com/ditto-assistant/ditto-subnet/commit/154e65f25eb9b761225210a2fd6a1c70bfdaee7d))

### Chores

- **deps**: Upgrade backroom workers-oauth-provider to 1.5.0
  ([#4067](https://github.com/ditto-assistant/ditto-subnet/pull/4067),
  [`dc35e4c`](https://github.com/ditto-assistant/ditto-subnet/commit/dc35e4caf79607003279e7c0beff4558250e5b80))

- **deps**: Upgrade coding, router, and unified starter kits to axum 0.8 and sha2 0.11
  ([#4068](https://github.com/ditto-assistant/ditto-subnet/pull/4068),
  [`e8616f3`](https://github.com/ditto-assistant/ditto-subnet/commit/e8616f3dff896d32c18b2ca66d923305a12dbc10))


## v0.600.0 (2026-12-30)

### Chores

- **deps-dev**: Upgrade dashboard vitest to 5.1.2
  ([#4066](https://github.com/ditto-assistant/ditto-subnet/pull/4066),
  [`de1d773`](https://github.com/ditto-assistant/ditto-subnet/commit/de1d773e1313f6ee03e3fdc56ef9b902c16d30e6))

### Features

- **infra**: Serve Executor v6.5-9B-FP8, DocPointer v3, and CPM v3 on aws-fast-executor
  ([#4064](https://github.com/ditto-assistant/ditto-subnet/pull/4064),
  [`8dcf649`](https://github.com/ditto-assistant/ditto-subnet/commit/8dcf649da1faa61b50a31443baee2ef7fdb04bff))

- **infra**: Upgrade aws-fast-executor to L40S with 131k context and vision
  ([#4065](https://github.com/ditto-assistant/ditto-subnet/pull/4065),
  [`2881432`](https://github.com/ditto-assistant/ditto-subnet/commit/28814322d8127d226927efe080bfe6c33c788884))


## v0.599.0 (2026-12-28)

### Features

- **platform**: Let an operator hold a generator for review
  ([#4063](https://github.com/ditto-assistant/ditto-subnet/pull/4063),
  [`4109f61`](https://github.com/ditto-assistant/ditto-subnet/commit/4109f61f9fb7db71f6721732751f9b9572ab4282))


## v0.598.1 (2026-12-28)

### Bug Fixes

- **platform**: Keep a single-pass score until the round's oracle credit settles
  ([#4062](https://github.com/ditto-assistant/ditto-subnet/pull/4062),
  [`0503bf2`](https://github.com/ditto-assistant/ditto-subnet/commit/0503bf2c0c4a48414c6b29876786568cc738ce37))


## v0.598.0 (2026-12-28)

### Features

- **platform**: Allow an occasional generator round while rounds are paused
  ([#4060](https://github.com/ditto-assistant/ditto-subnet/pull/4060),
  [`8de121d`](https://github.com/ditto-assistant/ditto-subnet/commit/8de121de346ea3fdc368f6d5b25aefc7419f91b4))


## v0.597.1 (2026-12-28)

### Bug Fixes

- **infra**: Retire idle SN118 preview network and controller launch access
  ([#4061](https://github.com/ditto-assistant/ditto-subnet/pull/4061),
  [`af10723`](https://github.com/ditto-assistant/ditto-subnet/commit/af107237c25bdeceaf342024d68e6889f8f131b1))

### Chores

- **deps**: Bump backroom react-query and workers-types
  ([#4030](https://github.com/ditto-assistant/ditto-subnet/pull/4030),
  [`c6ab846`](https://github.com/ditto-assistant/ditto-subnet/commit/c6ab8468d5ce53b8beb407f4a326aa62219e417e))

- **deps**: Bump dashboard solid-js to 1.9.21
  ([#4029](https://github.com/ditto-assistant/ditto-subnet/pull/4029),
  [`069a249`](https://github.com/ditto-assistant/ditto-subnet/commit/069a24991b72239508219bbe7ec45ba0e3514d0e))

- **deps**: Bump google-github-actions/auth and create-github-app-token
  ([#4014](https://github.com/ditto-assistant/ditto-subnet/pull/4014),
  [`2d715f5`](https://github.com/ditto-assistant/ditto-subnet/commit/2d715f538cd591a58b8d351619aedce20b3fe414))

- **deps**: Bump wandb from 0.28.0 to 0.30.0
  ([#4027](https://github.com/ditto-assistant/ditto-subnet/pull/4027),
  [`738408f`](https://github.com/ditto-assistant/ditto-subnet/commit/738408f70c3a768925b771f9eb2dc404ec0c9aa8))

### Documentation

- **skills**: Say that the CLI asks before it uses a credit
  ([#4057](https://github.com/ditto-assistant/ditto-subnet/pull/4057),
  [`1264a04`](https://github.com/ditto-assistant/ditto-subnet/commit/1264a045307897c6ee5bb3af8f4166ed1b0e351c))


## v0.597.0 (2026-12-28)

### Features

- **platform,miner-cli**: Use a free upload credit without flags
  ([#4056](https://github.com/ditto-assistant/ditto-subnet/pull/4056),
  [`e151740`](https://github.com/ditto-assistant/ditto-subnet/commit/e15174093f305be233d238fcf62b5ecf8ab66d00))


## v0.596.0 (2026-12-27)

### Features

- **platform**: Accept Mac job results from Ditto's backend
  ([#4054](https://github.com/ditto-assistant/ditto-subnet/pull/4054),
  [`79e2c80`](https://github.com/ditto-assistant/ditto-subnet/commit/79e2c8034068fefe334a14bf01a210ab314df5e1))


## v0.595.1 (2026-12-27)

### Bug Fixes

- **platform**: Require signed Mac heartbeats and honest isolation labels
  ([#4053](https://github.com/ditto-assistant/ditto-subnet/pull/4053),
  [`e005df8`](https://github.com/ditto-assistant/ditto-subnet/commit/e005df82162af15c14a9b5a340ad121ad6677db2))


## v0.595.0 (2026-12-27)

### Features

- **infra**: Serve Executor v6.4-9B-FP8 on aws-fast-executor L4
  ([#4052](https://github.com/ditto-assistant/ditto-subnet/pull/4052),
  [`6cd04a0`](https://github.com/ditto-assistant/ditto-subnet/commit/6cd04a0a83f94620ba75ca0f77c703bb4f5618f2))

- **platform,backroom**: Let operators decline a PoPI reward
  ([#4051](https://github.com/ditto-assistant/ditto-subnet/pull/4051),
  [`8ce6c5a`](https://github.com/ditto-assistant/ditto-subnet/commit/8ce6c5a55448ee7274d73db629545f6c04e6078e))


## v0.594.1 (2026-12-27)

### Bug Fixes

- **dashboard**: Show the current SN118 emission split
  ([#4050](https://github.com/ditto-assistant/ditto-subnet/pull/4050),
  [`b33edb5`](https://github.com/ditto-assistant/ditto-subnet/commit/b33edb54c6cec2bd16749733875bfbfd58c21e63))


## v0.594.0 (2026-12-27)

### Chores

- **infra**: Require verified operators on production PoPI writes
  ([#4049](https://github.com/ditto-assistant/ditto-subnet/pull/4049),
  [`d77ae92`](https://github.com/ditto-assistant/ditto-subnet/commit/d77ae92b7d56aab8281e4e4870a209b57a8bd249))

### Features

- **platform**: Let any registered hotkey of the owner use a granted credit
  ([#4048](https://github.com/ditto-assistant/ditto-subnet/pull/4048),
  [`5d3392f`](https://github.com/ditto-assistant/ditto-subnet/commit/5d3392fd4ef834727920839b505ddbb493782b0c))


## v0.593.0 (2026-12-27)

### Features

- **platform**: Move uploads that got no fair try to the new bench for free
  ([#4047](https://github.com/ditto-assistant/ditto-subnet/pull/4047),
  [`092730f`](https://github.com/ditto-assistant/ditto-subnet/commit/092730f4b35a3f95dccc944952bfd47a411bdcc9))


## v0.592.0 (2026-12-27)

### Features

- **platform**: Let an operator give one free upload credit
  ([#4046](https://github.com/ditto-assistant/ditto-subnet/pull/4046),
  [`bb195a2`](https://github.com/ditto-assistant/ditto-subnet/commit/bb195a2187f25d48ffcdb2e80fbe3b9d5bcca868))


## v0.591.0 (2026-12-27)

### Features

- **platform**: Store what a fingerprint could read, and replay it before use
  ([#4045](https://github.com/ditto-assistant/ditto-subnet/pull/4045),
  [`260b513`](https://github.com/ditto-assistant/ditto-subnet/commit/260b5139eed1203af9cd4cc1162876756cf0f406))


## v0.590.2 (2026-12-27)

### Bug Fixes

- **platform**: Keep copy checks working across a reference refresh
  ([#4042](https://github.com/ditto-assistant/ditto-subnet/pull/4042),
  [`a7acb6e`](https://github.com/ditto-assistant/ditto-subnet/commit/a7acb6e992f50db03f62c7446b245c843a80d38c))

- **scorer**: Make sure an agent image is removed after its run
  ([#4044](https://github.com/ditto-assistant/ditto-subnet/pull/4044),
  [`3280c54`](https://github.com/ditto-assistant/ditto-subnet/commit/3280c54facbec0b4542ce6ab5f8879a3ce136759))


## v0.590.1 (2026-12-27)

### Bug Fixes

- **platform**: Compare new agents with every season's agents in the copy gate
  ([#4043](https://github.com/ditto-assistant/ditto-subnet/pull/4043),
  [`babf541`](https://github.com/ditto-assistant/ditto-subnet/commit/babf5411da12b35f27c36a45ba843ea5bab255e6))


## v0.590.0 (2026-12-27)

### Features

- **platform,backroom**: Recheck merged contributions daily and alert on lost ones
  ([#4039](https://github.com/ditto-assistant/ditto-subnet/pull/4039),
  [`a7136bc`](https://github.com/ditto-assistant/ditto-subnet/commit/a7136bce06cbe4d10b22dbb0d2d32a306aee5e12))

- **platform,backroom,infra**: Add a switch to require verified operators on PoPI writes
  ([#4041](https://github.com/ditto-assistant/ditto-subnet/pull/4041),
  [`92e64f4`](https://github.com/ditto-assistant/ditto-subnet/commit/92e64f4f73c2d371dd93bec3e870d21496f4a23b))


## v0.589.1 (2026-12-27)

### Bug Fixes

- **dashboard**: Style links and lists in the merged contributions section
  ([#4040](https://github.com/ditto-assistant/ditto-subnet/pull/4040),
  [`6c77cad`](https://github.com/ditto-assistant/ditto-subnet/commit/6c77cade8bc53f5e540d38ff6c9b78f059c2f20c))


## v0.589.0 (2026-12-27)

### Documentation

- **popi**: Explain merged contributions and their operator steps
  ([#4037](https://github.com/ditto-assistant/ditto-subnet/pull/4037),
  [`3b37e77`](https://github.com/ditto-assistant/ditto-subnet/commit/3b37e77520470195a62a3b38730f110099c308a1))

### Features

- **platform,backroom**: Record the verified operator on PoPI writes
  ([#4038](https://github.com/ditto-assistant/ditto-subnet/pull/4038),
  [`c185d96`](https://github.com/ditto-assistant/ditto-subnet/commit/c185d96f8f113d1f7fff204ff24e3f2f9c21f2ad))


## v0.588.0 (2026-12-27)

### Bug Fixes

- **platform**: Skip the board rebuild while a conversation assessment runs
  ([#4036](https://github.com/ditto-assistant/ditto-subnet/pull/4036),
  [`4ae2383`](https://github.com/ditto-assistant/ditto-subnet/commit/4ae2383eb7857d5f5c6801e6397ef230f96ab9fa))

### Features

- **backroom,dashboard**: Show merged contributions as an unpaid preview
  ([#4035](https://github.com/ditto-assistant/ditto-subnet/pull/4035),
  [`3d96929`](https://github.com/ditto-assistant/ditto-subnet/commit/3d96929a071126d7aa7400538d6db8d3a98de3f8))


## v0.587.0 (2026-12-27)

### Features

- **backroom**: Compute PoPI merge proofs from the repo and merge commit
  ([#4034](https://github.com/ditto-assistant/ditto-subnet/pull/4034),
  [`749e1ed`](https://github.com/ditto-assistant/ditto-subnet/commit/749e1ed007193797e67e06719944bdcd77b76c8d))


## v0.586.0 (2026-12-27)

### Features

- **platform**: Approve, mint and preview merged contributions at a zero share
  ([#4033](https://github.com/ditto-assistant/ditto-subnet/pull/4033),
  [`d8d1bb8`](https://github.com/ditto-assistant/ditto-subnet/commit/d8d1bb8de3834fb65af9e1c6be85c7568fef7142))


## v0.585.0 (2026-12-27)

### Features

- **platform**: Verify merged contributions from GitHub
  ([#4024](https://github.com/ditto-assistant/ditto-subnet/pull/4024),
  [`6d7e095`](https://github.com/ditto-assistant/ditto-subnet/commit/6d7e0958b71b11477bf734cb54ce0959337e0473))


## v0.584.0 (2026-12-27)

### Features

- **platform,backroom,miner-cli**: Show the receipt log and what is ready to reward
  ([#4023](https://github.com/ditto-assistant/ditto-subnet/pull/4023),
  [`ee159fb`](https://github.com/ditto-assistant/ditto-subnet/commit/ee159fbbac9ff8e6e4db5f37f677608991c10307))


## v0.583.1 (2026-12-27)

### Bug Fixes

- **ci**: Retry the release's read of a tag it just pushed
  ([#4022](https://github.com/ditto-assistant/ditto-subnet/pull/4022),
  [`63837c1`](https://github.com/ditto-assistant/ditto-subnet/commit/63837c130df82dff14c07f9795ced33037a089df))

### Chores

- **deps**: Bump dashboard solid-query to 5.108.9
  ([#4017](https://github.com/ditto-assistant/ditto-subnet/pull/4017),
  [`60f303b`](https://github.com/ditto-assistant/ditto-subnet/commit/60f303b54228656a333279fe4c4ef5380a034f99))

- **deps**: Bump filelock and async-substrate-interface
  ([#4018](https://github.com/ditto-assistant/ditto-subnet/pull/4018),
  [`0486d5f`](https://github.com/ditto-assistant/ditto-subnet/commit/0486d5fca4abd908c07837f5355a19294b0c437b))

- **deps**: Bump platform filelock, python-multipart and playwright
  ([#4019](https://github.com/ditto-assistant/ditto-subnet/pull/4019),
  [`45e29ce`](https://github.com/ditto-assistant/ditto-subnet/commit/45e29ce6401baac45cb335c6455c6fef89c9a876))

- **deps**: Bump python minor/patch group in workers/screener
  ([#4013](https://github.com/ditto-assistant/ditto-subnet/pull/4013),
  [`e1d9e0a`](https://github.com/ditto-assistant/ditto-subnet/commit/e1d9e0a7dcbeed61d640cf3f9be56364bb86b870))

- **deps**: Bump starter-kit clap to 4.6.10
  ([#4020](https://github.com/ditto-assistant/ditto-subnet/pull/4020),
  [`a067891`](https://github.com/ditto-assistant/ditto-subnet/commit/a0678917af12bce0f98a790d33d0d34ea5e595cf))

- **deps**: Refresh golang 1.27.5-bookworm digest in services/dittobench-api
  ([#4010](https://github.com/ditto-assistant/ditto-subnet/pull/4010),
  [`66f4056`](https://github.com/ditto-assistant/ditto-subnet/commit/66f4056875432952d9e4a0733ee6769082a56b2c))

- **deps**: Refresh node 24.24.0 image digests in services/dittobench-api
  ([#4009](https://github.com/ditto-assistant/ditto-subnet/pull/4009),
  [`dd4a1ee`](https://github.com/ditto-assistant/ditto-subnet/commit/dd4a1ee873baaeaca2938aa06c9ba7d6dbcb9a3e))


## v0.583.0 (2026-12-27)

### Features

- **platform**: Add the merged-contribution PoPI bucket at a zero share
  ([#4016](https://github.com/ditto-assistant/ditto-subnet/pull/4016),
  [`211121c`](https://github.com/ditto-assistant/ditto-subnet/commit/211121c68c93918169e3717059d554ace0b1058e))


## v0.582.0 (2026-12-27)

### Features

- **platform,backroom**: Make receipt shipping details optional and log every change
  ([#4021](https://github.com/ditto-assistant/ditto-subnet/pull/4021),
  [`17d1ad6`](https://github.com/ditto-assistant/ditto-subnet/commit/17d1ad63962ae026795d63c6f531363874ff2832))


## v0.581.4 (2026-12-27)

### Bug Fixes

- **platform**: Make the anti-copy fingerprint backfill fast, ordered and stoppable
  ([#4015](https://github.com/ditto-assistant/ditto-subnet/pull/4015),
  [`7ac570a`](https://github.com/ditto-assistant/ditto-subnet/commit/7ac570a16a3a51a23a65074431c944b146df7418))

### Chores

- Refresh starter-kit anti-copy reference
  ([#3630](https://github.com/ditto-assistant/ditto-subnet/pull/3630),
  [`c99e439`](https://github.com/ditto-assistant/ditto-subnet/commit/c99e43900423e481820ae909a2ddaeec8a31535a))

- **deps**: Bump Backroom build tooling
  ([#3997](https://github.com/ditto-assistant/ditto-subnet/pull/3997),
  [`ec6c140`](https://github.com/ditto-assistant/ditto-subnet/commit/ec6c1403ffcd8801aed8d420eed01b1ce339083d))

- **deps**: Bump Backroom runtime packages
  ([#4007](https://github.com/ditto-assistant/ditto-subnet/pull/4007),
  [`7e6212e`](https://github.com/ditto-assistant/ditto-subnet/commit/7e6212eded0fba6ba5a549ee400ee2c00e7c7b80))

### Continuous Integration

- Build with Go 1.27.5 ([#4006](https://github.com/ditto-assistant/ditto-subnet/pull/4006),
  [`5b3b203`](https://github.com/ditto-assistant/ditto-subnet/commit/5b3b203d06432e3f1434eb2cdf2c3cfeffa3ef42))


## v0.581.3 (2026-12-27)

### Bug Fixes

- Update sandbox Docker daemon to 29.10.2
  ([#3419](https://github.com/ditto-assistant/ditto-subnet/pull/3419),
  [`3445abe`](https://github.com/ditto-assistant/ditto-subnet/commit/3445abee64a9551b43e3096e597eedf817705d0d))


## v0.581.2 (2026-12-27)

### Performance Improvements

- **model-relay**: Stop queuing on ticket and route rows
  ([#1747](https://github.com/ditto-assistant/ditto-subnet/pull/1747),
  [`a85fc09`](https://github.com/ditto-assistant/ditto-subnet/commit/a85fc0906aa314b10f7f2e5288441523a0069b4c))


## v0.581.1 (2026-12-27)

### Bug Fixes

- Fail closed during sandbox firewall setup
  ([#3418](https://github.com/ditto-assistant/ditto-subnet/pull/3418),
  [`5e0c00d`](https://github.com/ditto-assistant/ditto-subnet/commit/5e0c00dc1ab6702147535129a18f467fbdd21e90))


## v0.581.0 (2026-12-27)

### Chores

- **tests**: Add a manual sandbox firewall suite
  ([#3435](https://github.com/ditto-assistant/ditto-subnet/pull/3435),
  [`075417e`](https://github.com/ditto-assistant/ditto-subnet/commit/075417ea4e746dfb9de3f38f58880ac50bbb727c))

### Documentation

- **rewards**: Explain service allocation and PoPI hybrid payouts
  ([#2847](https://github.com/ditto-assistant/ditto-subnet/pull/2847),
  [`85670b4`](https://github.com/ditto-assistant/ditto-subnet/commit/85670b46b0c98405d900dd8e1edcf98b7b86c7fc))

### Features

- **backroom**: Add miner fee address history and CSV export
  ([#1815](https://github.com/ditto-assistant/ditto-subnet/pull/1815),
  [`90fa107`](https://github.com/ditto-assistant/ditto-subnet/commit/90fa10794b74d86c7038caaccef9919596ee8b9f))

- **platform**: Add resumable S3 archival and bounded pruning for inference_requests
  ([#3713](https://github.com/ditto-assistant/ditto-subnet/pull/3713),
  [`4c79e16`](https://github.com/ditto-assistant/ditto-subnet/commit/4c79e160870c2fbbbbb2545f3f58f77b0a820b6c))

- **screener**: Gzip screened image archives
  ([#1013](https://github.com/ditto-assistant/ditto-subnet/pull/1013),
  [`e99a3d9`](https://github.com/ditto-assistant/ditto-subnet/commit/e99a3d9027ca0138633f93019ae05fd02a2d4cbd))


## v0.580.0 (2026-12-27)

### Bug Fixes

- **infra**: Narrow the team sudo grant to exact ditto units
  ([#3995](https://github.com/ditto-assistant/ditto-subnet/pull/3995),
  [`db25688`](https://github.com/ditto-assistant/ditto-subnet/commit/db256880fc40c246a91b0d896641d6c5374a319c))

### Chores

- **deps**: Bump platform Python group except fastapi, bittensor and tree-sitter
  ([#4002](https://github.com/ditto-assistant/ditto-subnet/pull/4002),
  [`195859a`](https://github.com/ditto-assistant/ditto-subnet/commit/195859a3b2f71d07d7b94aae3b5e742585a377e5))

- **deps**: Bump root Python group except wandb
  ([#4003](https://github.com/ditto-assistant/ditto-subnet/pull/4003),
  [`c708cb5`](https://github.com/ditto-assistant/ditto-subnet/commit/c708cb5a84ba7e1293fc393b155668b7de309b17))

### Documentation

- **bounty**: Add an issue template and mark claiming as implemented
  ([#3998](https://github.com/ditto-assistant/ditto-subnet/pull/3998),
  [`fe24ca6`](https://github.com/ditto-assistant/ditto-subnet/commit/fe24ca661a3cc991aff8520488048595b2838ab4))

### Features

- **starter-kit**: Batch seed embeddings
  ([#707](https://github.com/ditto-assistant/ditto-subnet/pull/707),
  [`37cad86`](https://github.com/ditto-assistant/ditto-subnet/commit/37cad86f2d24212ca594f83955072fe5ae37392d))


## v0.579.0 (2026-12-27)

### Bug Fixes

- Remove vulnerable SSH client from Pylon image
  ([#3423](https://github.com/ditto-assistant/ditto-subnet/pull/3423),
  [`e7fb4c8`](https://github.com/ditto-assistant/ditto-subnet/commit/e7fb4c8a64535f256f088e7ffc1466465150a2bf))

- **dashboard**: Stop the retest card printing NaN as the current score
  ([#3989](https://github.com/ditto-assistant/ditto-subnet/pull/3989),
  [`cc2587b`](https://github.com/ditto-assistant/ditto-subnet/commit/cc2587bf742b838ae3813ce4c2046384293a3dff))

- **infra**: Bound Platform pm2 logs with hourly copytruncate logrotate
  ([#3711](https://github.com/ditto-assistant/ditto-subnet/pull/3711),
  [`3c40294`](https://github.com/ditto-assistant/ditto-subnet/commit/3c40294a119a4172a6a179b12bf9475c42ec508a))

- **platform**: Keep shadow submissions out of the validator ledger
  ([#3990](https://github.com/ditto-assistant/ditto-subnet/pull/3990),
  [`f11c213`](https://github.com/ditto-assistant/ditto-subnet/commit/f11c2130b93b16e318e79e582381b92839ac2edd))

- **screener**: Retry a failed public replay lease renewal
  ([#3993](https://github.com/ditto-assistant/ditto-subnet/pull/3993),
  [`2bc9b61`](https://github.com/ditto-assistant/ditto-subnet/commit/2bc9b61c94544bfc9e987fb8e0ece7fd7b90290d))

### Chores

- **deps**: Bump dashboard minor/patch group and sync both lockfiles
  ([#3992](https://github.com/ditto-assistant/ditto-subnet/pull/3992),
  [`0970106`](https://github.com/ditto-assistant/ditto-subnet/commit/09701066529673eb73d2e2f0be56c50c7fcbf0a0))

- **deps**: Bump go-schnorrkel to 1.1.1 in services/dittobench-api
  ([#3970](https://github.com/ditto-assistant/ditto-subnet/pull/3970),
  [`7b3d057`](https://github.com/ditto-assistant/ditto-subnet/commit/7b3d057e559c1e1fc04e37b3d6874c31e6b60449))

- **deps**: Bump golang to 1.27.5-alpine in services/dittobench-api
  ([#3971](https://github.com/ditto-assistant/ditto-subnet/pull/3971),
  [`4219244`](https://github.com/ditto-assistant/ditto-subnet/commit/4219244d69bb458a9b0489c7f3dc036d15f02623))

- **deps**: Bump model-relay Go modules and regenerate sqlc
  ([#3991](https://github.com/ditto-assistant/ditto-subnet/pull/3991),
  [`ed19eb4`](https://github.com/ditto-assistant/ditto-subnet/commit/ed19eb4c1e66112393c30fc3d3d24e0f639d9f8c))

- **deps**: Bump python minor/patch group in services/cpm-scorer
  ([#3976](https://github.com/ditto-assistant/ditto-subnet/pull/3976),
  [`21bc545`](https://github.com/ditto-assistant/ditto-subnet/commit/21bc5455b1a9635c50620f3c175c3c4bd229b404))

- **deps**: Bump python minor/patch group in workers/screener
  ([#3977](https://github.com/ditto-assistant/ditto-subnet/pull/3977),
  [`a3ad69c`](https://github.com/ditto-assistant/ditto-subnet/commit/a3ad69cc9eff6e3c055117e719280a46f4383a5f))

- **deps**: Bump starter-kit crates except ort
  ([#3994](https://github.com/ditto-assistant/ditto-subnet/pull/3994),
  [`0e30b6e`](https://github.com/ditto-assistant/ditto-subnet/commit/0e30b6e60bf5d6394f3d4bc2c027e0d0cea11ac2))

- **deps-dev**: Bump ruff to 0.17.8 in research/dittobench-coding-datagen
  ([#3974](https://github.com/ditto-assistant/ditto-subnet/pull/3974),
  [`3e8a6ab`](https://github.com/ditto-assistant/ditto-subnet/commit/3e8a6aba542b26bf5e77e89ce0d80d0331547a10))

- **deps-dev**: Bump ruff to 0.17.8 in services/screener-orchestrator
  ([#3972](https://github.com/ditto-assistant/ditto-subnet/pull/3972),
  [`49d4060`](https://github.com/ditto-assistant/ditto-subnet/commit/49d4060594e734d9e480b213ff900c0ce20b85ad))

### Features

- **platform**: Support TLS and mTLS SSLContext for asyncpg and Alembic
  ([#3712](https://github.com/ditto-assistant/ditto-subnet/pull/3712),
  [`628fe1d`](https://github.com/ditto-assistant/ditto-subnet/commit/628fe1db1a7c36b82ad6e3929e13e9c18b4d3ead))


## v0.578.1 (2026-12-26)

### Bug Fixes

- **platform**: Retry a payment block our providers have not reached yet
  ([#3986](https://github.com/ditto-assistant/ditto-subnet/pull/3986),
  [`ae1189b`](https://github.com/ditto-assistant/ditto-subnet/commit/ae1189b298ef076334b2054c570dae2beb068cc0))

### Documentation

- **miner**: Align copy rules with the released-source ruling
  ([#3988](https://github.com/ditto-assistant/ditto-subnet/pull/3988),
  [`1477ab4`](https://github.com/ditto-assistant/ditto-subnet/commit/1477ab4850bccb4e592cac90fd4d3fbc2dc0517f))


## v0.578.0 (2026-12-25)

### Features

- Add one-time nonce replay protection to validator and screener heartbeats
  ([#3887](https://github.com/ditto-assistant/ditto-subnet/pull/3887),
  [`4fa3c85`](https://github.com/ditto-assistant/ditto-subnet/commit/4fa3c852956529810ff42d18c11eafed88851154))


## v0.577.1 (2026-12-25)

### Bug Fixes

- **platform**: Enforce signed nonce auth on transcript PUT
  ([#3979](https://github.com/ditto-assistant/ditto-subnet/pull/3979),
  [`ca08955`](https://github.com/ditto-assistant/ditto-subnet/commit/ca0895587823ccb51a72bf2aad4b267d0ca84566))

- **validator**: Keep idle slots polling through a platform restart
  ([#3987](https://github.com/ditto-assistant/ditto-subnet/pull/3987),
  [`cf6d8ca`](https://github.com/ditto-assistant/ditto-subnet/commit/cf6d8ca2ca423b0546ef1f2f8d6b8fbebbec966e))


## v0.577.0 (2026-12-25)

### Bug Fixes

- **platform**: Exclude mac_runner_security from PoPI gate slice
  ([#3981](https://github.com/ditto-assistant/ditto-subnet/pull/3981),
  [`edc63fa`](https://github.com/ditto-assistant/ditto-subnet/commit/edc63fa3451ff6f02c4004090446295acfda7d99))

- **platform**: Harden payment block-hash binding and missing-block handling
  ([#3894](https://github.com/ditto-assistant/ditto-subnet/pull/3894),
  [`8b1033a`](https://github.com/ditto-assistant/ditto-subnet/commit/8b1033af13a72788fc39cc8fce4c9c57b0404767))

- **screener**: Require non-root USER in screened miner images
  ([#3898](https://github.com/ditto-assistant/ditto-subnet/pull/3898),
  [`8502b16`](https://github.com/ditto-assistant/ditto-subnet/commit/8502b1653087235a49ad9fe7069e7668dc0e1137))

### Features

- **infra,platform**: Alert the owner when database backups, drills or keys fail
  ([#3965](https://github.com/ditto-assistant/ditto-subnet/pull/3965),
  [`239fad9`](https://github.com/ditto-assistant/ditto-subnet/commit/239fad982b54fb2c8f4080a05f8cfbf0d61cf6f5))


## v0.576.0 (2026-12-25)

### Features

- **platform**: Expose validator 48h run health and multi-slot stalls
  ([#3984](https://github.com/ditto-assistant/ditto-subnet/pull/3984),
  [`66d4832`](https://github.com/ditto-assistant/ditto-subnet/commit/66d4832ce693f499054507e6c4b5f41fa98c5ffa))


## v0.575.4 (2026-12-25)

### Bug Fixes

- **platform**: Rebind stranded replacement tickets off reserved slots
  ([#3982](https://github.com/ditto-assistant/ditto-subnet/pull/3982),
  [`3d2096d`](https://github.com/ditto-assistant/ditto-subnet/commit/3d2096dbf614734c245e79dbe6ea950e1221c5e8))

### Documentation

- Clarify public transcript telemetry publication
  ([#3980](https://github.com/ditto-assistant/ditto-subnet/pull/3980),
  [`ab59670`](https://github.com/ditto-assistant/ditto-subnet/commit/ab596707fd9e03bd61c06bff87702a497673ce3e))


## v0.575.3 (2026-12-25)

### Bug Fixes

- **infra**: Restrict Gamma Terraform Apply to existing signer identities
  ([#3964](https://github.com/ditto-assistant/ditto-subnet/pull/3964),
  [`faf41fd`](https://github.com/ditto-assistant/ditto-subnet/commit/faf41fdcd9923b757bb1a21952c62e42c5ddd540))

- **platform**: Reopen agents finalized below a raised score quorum
  ([#3978](https://github.com/ditto-assistant/ditto-subnet/pull/3978),
  [`9846551`](https://github.com/ditto-assistant/ditto-subnet/commit/98465511de64b304d26f3bb018ce9e8be1a79213))


## v0.575.2 (2026-12-25)

### Bug Fixes

- **platform**: Honor PoPI weight envelope in validator pin matching
  ([#3969](https://github.com/ditto-assistant/ditto-subnet/pull/3969),
  [`64f0217`](https://github.com/ditto-assistant/ditto-subnet/commit/64f021724c46e02bcd285322bf7e8b0445ba9182))


## v0.575.1 (2026-12-24)

### Bug Fixes

- **dashboard**: Collapse mobile shell header into compact bar and drawer
  ([#3963](https://github.com/ditto-assistant/ditto-subnet/pull/3963),
  [`437f795`](https://github.com/ditto-assistant/ditto-subnet/commit/437f7957501c246af6f65d66c894bc4f37a00f4c))

### Chores

- **deps**: Bump alpine 3.25 digest in services/dittobench-api
  ([#3947](https://github.com/ditto-assistant/ditto-subnet/pull/3947),
  [`242330d`](https://github.com/ditto-assistant/ditto-subnet/commit/242330df689ef0c9ce20081e02cb87c86408deee))

- **deps**: Bump docker cli to 29.10.2 in services/dittobench-api
  ([#3941](https://github.com/ditto-assistant/ditto-subnet/pull/3941),
  [`69633da`](https://github.com/ditto-assistant/ditto-subnet/commit/69633da640e5f166422a221a60838edeb1867b1f))

- **deps**: Bump github actions group with 2 updates
  ([#3952](https://github.com/ditto-assistant/ditto-subnet/pull/3952),
  [`5daaaee`](https://github.com/ditto-assistant/ditto-subnet/commit/5daaaee38d5ec1030b65073f9efff9daf7460b8f))

- **deps**: Bump golang.org/x/crypto to 0.62.0 in services/dittobench-api
  ([#3940](https://github.com/ditto-assistant/ditto-subnet/pull/3940),
  [`0480d3f`](https://github.com/ditto-assistant/ditto-subnet/commit/0480d3feddb5ac397788b478d5009c1049c4ac4d))

- **deps**: Bump mypy to 2.5.0 in research/dittobench-coding-datagen
  ([#3944](https://github.com/ditto-assistant/ditto-subnet/pull/3944),
  [`2694d22`](https://github.com/ditto-assistant/ditto-subnet/commit/2694d2239e49248e504d300b0bb76bd726325bb1))

- **deps**: Bump mypy to 2.5.0 in services/screener-orchestrator
  ([#3945](https://github.com/ditto-assistant/ditto-subnet/pull/3945),
  [`8cd314e`](https://github.com/ditto-assistant/ditto-subnet/commit/8cd314e6105ae4d0217a5045f01f4fc4c5495bb2))

- **deps**: Bump python minor/patch group in services/cpm-scorer
  ([#3849](https://github.com/ditto-assistant/ditto-subnet/pull/3849),
  [`216f583`](https://github.com/ditto-assistant/ditto-subnet/commit/216f583166f0bb718daa43482fbac334b65ecd1e))

- **deps**: Bump python minor/patch group in workers/screener
  ([#3948](https://github.com/ditto-assistant/ditto-subnet/pull/3948),
  [`5f8de5f`](https://github.com/ditto-assistant/ditto-subnet/commit/5f8de5f0717ed2654113b81a41413527200534b9))

- **deps**: Bump tokio to 1.54.2 in miners/dittobench-coding-starter-kit
  ([#3943](https://github.com/ditto-assistant/ditto-subnet/pull/3943),
  [`6ed5672`](https://github.com/ditto-assistant/ditto-subnet/commit/6ed56727c6f4b60e509af2fb38847d4404466a2b))

- **deps**: Bump tokio to 1.54.2 in miners/dittobench-router-starter-kit
  ([#3938](https://github.com/ditto-assistant/ditto-subnet/pull/3938),
  [`3050881`](https://github.com/ditto-assistant/ditto-subnet/commit/3050881480cbead3b4f1182061dfac4c7a83fbbd))

- **deps**: Bump tokio to 1.54.2 in miners/dittobench-unified-starter-kit
  ([#3939](https://github.com/ditto-assistant/ditto-subnet/pull/3939),
  [`0e25802`](https://github.com/ditto-assistant/ditto-subnet/commit/0e25802d15fa4467a1f7d324a5e0636f83bed03d))


## v0.575.0 (2026-12-24)

### Bug Fixes

- **release**: Map the removed oracle harness and plan releases on every PR
  ([#3967](https://github.com/ditto-assistant/ditto-subnet/pull/3967),
  [`9ab9933`](https://github.com/ditto-assistant/ditto-subnet/commit/9ab99339f1b606b6436b6bf495a6681a21f607f7))

### Features

- **generator**: Build the frontier oracle into the scorer
  ([#3966](https://github.com/ditto-assistant/ditto-subnet/pull/3966),
  [`8b4161c`](https://github.com/ditto-assistant/ditto-subnet/commit/8b4161c48fd553a882208f8bb7e6d00a64273efd))


## v0.574.0 (2026-12-24)

### Features

- **datagen**: Stage bench v21, the everyday-use contract
  ([#3934](https://github.com/ditto-assistant/ditto-subnet/pull/3934),
  [`e85187e`](https://github.com/ditto-assistant/ditto-subnet/commit/e85187ee0a8f749a54f7e1a3d00ceb06e11706e5))


## v0.573.0 (2026-12-24)

### Bug Fixes

- **infra**: Raise docpointer GPU memory cap to 3.5 GiB on L4
  ([#3917](https://github.com/ditto-assistant/ditto-subnet/pull/3917),
  [`24abe8e`](https://github.com/ditto-assistant/ditto-subnet/commit/24abe8e5780bb8a82ec5756aaa9aad22602a4fd5))

- **infra**: Separate privileged IAM changes from routine Terraform applies
  ([#3962](https://github.com/ditto-assistant/ditto-subnet/pull/3962),
  [`8fe70ff`](https://github.com/ditto-assistant/ditto-subnet/commit/8fe70ffa3a5f477e248cb7718a78093a471e6c60))

### Chores

- **infra**: Pin the Platform database disk at 200 GB
  ([#3959](https://github.com/ditto-assistant/ditto-subnet/pull/3959),
  [`b89f29e`](https://github.com/ditto-assistant/ditto-subnet/commit/b89f29ec961fd3570ab8c03f79ec527cc88ac7b8))

### Features

- **infra**: Serve Executor v6.3-9B-FP8 on aws-fast-executor L4
  ([#3960](https://github.com/ditto-assistant/ditto-subnet/pull/3960),
  [`17b3edb`](https://github.com/ditto-assistant/ditto-subnet/commit/17b3edb61468969d5215573383ccee440d89bdcc))

- **platform,backroom**: Check single-pass generator scores before they are final
  ([#3961](https://github.com/ditto-assistant/ditto-subnet/pull/3961),
  [`25643aa`](https://github.com/ditto-assistant/ditto-subnet/commit/25643aaa9596f7725a5e9a0b677970f5317d50e0))


## v0.572.0 (2026-12-24)

### Bug Fixes

- **platform**: Count only active-bench work in PoPI deferred liability
  ([#3956](https://github.com/ditto-assistant/ditto-subnet/pull/3956),
  [`462cd8c`](https://github.com/ditto-assistant/ditto-subnet/commit/462cd8c39d162e05771d0fc8d5f4ec2e948890b3))

### Features

- **platform**: Add the public SN118 documentation hub at /docs
  ([#3957](https://github.com/ditto-assistant/ditto-subnet/pull/3957),
  [`4683c46`](https://github.com/ditto-assistant/ditto-subnet/commit/4683c4618d01b737ef2bbb337b075a0475fb91fb))


## v0.571.1 (2026-12-24)

### Bug Fixes

- **infra**: Isolate the hosted DittoBench runtime from default Compute
  ([#3958](https://github.com/ditto-assistant/ditto-subnet/pull/3958),
  [`bed29ca`](https://github.com/ditto-assistant/ditto-subnet/commit/bed29ca564de9aa5cdec76e141cb2df3a3eec5d6))


## v0.571.0 (2026-12-24)

### Features

- **platform,backroom,infra**: Archive old dueling slice bytes and watch the database disk
  ([#3955](https://github.com/ditto-assistant/ditto-subnet/pull/3955),
  [`a08d8ff`](https://github.com/ditto-assistant/ditto-subnet/commit/a08d8ff4f6a167e0d420c88522962ce9fc850e98))


## v0.570.0 (2026-12-24)

### Features

- **platform,backroom**: Require measured impact before minting agent PoPI receipts
  ([#3933](https://github.com/ditto-assistant/ditto-subnet/pull/3933),
  [`84e7ad0`](https://github.com/ditto-assistant/ditto-subnet/commit/84e7ad0f1c89244885c9d04a5e95e16dc409e0f7))


## v0.569.0 (2026-12-23)

### Bug Fixes

- **backroom**: Patch Hono and postcss-selector-parser
  ([#3954](https://github.com/ditto-assistant/ditto-subnet/pull/3954),
  [`8e7febf`](https://github.com/ditto-assistant/ditto-subnet/commit/8e7febfc0395b315e4021ab9abeca3c7e280aabd))

### Features

- **platform,backroom**: Add PoPI unit economics, council cost metering, and desktop council feed
  ([#3953](https://github.com/ditto-assistant/ditto-subnet/pull/3953),
  [`69fa868`](https://github.com/ditto-assistant/ditto-subnet/commit/69fa8686769895b8f273c4ca745acb2f6688a2b7))

- **platform,backroom**: Pause generator uploads without stopping dueling seasons
  ([#3942](https://github.com/ditto-assistant/ditto-subnet/pull/3942),
  [`d6fc8bf`](https://github.com/ditto-assistant/ditto-subnet/commit/d6fc8bf7c2b893b352abecfcfb48d698212199f4))


## v0.568.0 (2026-12-23)

### Features

- **platform,backroom**: Score new generators with a single-pass scorer
  ([#3935](https://github.com/ditto-assistant/ditto-subnet/pull/3935),
  [`614e0e7`](https://github.com/ditto-assistant/ditto-subnet/commit/614e0e7ba44a2e923e21538850120e2d1be53755))


## v0.567.6 (2026-12-23)

### Bug Fixes

- **platform,backroom**: Keep released source public to copy checks and run seasons under disclosure
  never ([#3937](https://github.com/ditto-assistant/ditto-subnet/pull/3937),
  [`598b518`](https://github.com/ditto-assistant/ditto-subnet/commit/598b518d403ac6a48e114188421213a541e638e4))


## v0.567.5 (2026-12-23)

### Bug Fixes

- **dittobench**: Retire the standalone OpenClaw benchmark adapter
  ([#3936](https://github.com/ditto-assistant/ditto-subnet/pull/3936),
  [`4ad1f35`](https://github.com/ditto-assistant/ditto-subnet/commit/4ad1f35c91f1d3aa45fa28251faf114cc1c3ff5a))


## v0.567.4 (2026-12-23)

### Bug Fixes

- **infra**: Keep the retired Gamma guard off on the production validator
  ([#3932](https://github.com/ditto-assistant/ditto-subnet/pull/3932),
  [`6b588a8`](https://github.com/ditto-assistant/ditto-subnet/commit/6b588a82060cadd1c101676e70b758ae0f49498d))

- **platform**: Stop counting silent Mac Compute nodes as active
  ([#3931](https://github.com/ditto-assistant/ditto-subnet/pull/3931),
  [`125b23c`](https://github.com/ditto-assistant/ditto-subnet/commit/125b23cd8871e752c323a3aa6ade0c0595a3e2ff))

- **platform**: Stop quoting generator queue waits while rounds are paused
  ([#3925](https://github.com/ditto-assistant/ditto-subnet/pull/3925),
  [`816db27`](https://github.com/ditto-assistant/ditto-subnet/commit/816db27425a445e2b051e3194dd356be0a82cd60))

### Performance Improvements

- **platform**: Read queue preview owner gates once for the fleet
  ([#3928](https://github.com/ditto-assistant/ditto-subnet/pull/3928),
  [`b360713`](https://github.com/ditto-assistant/ditto-subnet/commit/b360713aa49461d518d84fa26bfd7c88b1d3075a))

- **platform**: Serve the activity page while its cache refreshes
  ([#3930](https://github.com/ditto-assistant/ditto-subnet/pull/3930),
  [`a93886e`](https://github.com/ditto-assistant/ditto-subnet/commit/a93886e8e660ba8cd7c9a2194dda565b3c774394))

- **platform**: Stop loading anti-copy sketches for the efficiency cohort
  ([#3929](https://github.com/ditto-assistant/ditto-subnet/pull/3929),
  [`edca3a3`](https://github.com/ditto-assistant/ditto-subnet/commit/edca3a3bfcea34b2ac2ecf07b5e686261589cc37))

- **platform**: Stop the score ledger rescanning its pool per row
  ([#3927](https://github.com/ditto-assistant/ditto-subnet/pull/3927),
  [`9da551c`](https://github.com/ditto-assistant/ditto-subnet/commit/9da551cc1133b75b314df106f4fc359bea585328))


## v0.567.3 (2026-12-23)

### Bug Fixes

- **platform**: Pay the PoPI gate slice once per owner and only for novel work
  ([#3923](https://github.com/ditto-assistant/ditto-subnet/pull/3923),
  [`da80085`](https://github.com/ditto-assistant/ditto-subnet/commit/da800850b8ef37edc01f106e53533d37d5f3019a))


## v0.567.2 (2026-12-23)

### Bug Fixes

- **dittobench**: Patch OpenClaw comparison adapter and domutils
  ([#3924](https://github.com/ditto-assistant/ditto-subnet/pull/3924),
  [`e0440c1`](https://github.com/ditto-assistant/ditto-subnet/commit/e0440c1350120b7b90da980c7ccf4fb52a9b376a))


## v0.567.1 (2026-12-23)

### Bug Fixes

- **platform,backroom**: Pause legacy generator rounds under single_pass_generator_gate
  ([#3922](https://github.com/ditto-assistant/ditto-subnet/pull/3922),
  [`ad61b69`](https://github.com/ditto-assistant/ditto-subnet/commit/ad61b693a9bf9268c9fd498526b03df9375ce9c4))


## v0.567.0 (2026-12-23)

### Features

- **platform**: Add PoPI track guides, SKILL.md, and security repo list
  ([#3921](https://github.com/ditto-assistant/ditto-subnet/pull/3921),
  [`cbdb9d3`](https://github.com/ditto-assistant/ditto-subnet/commit/cbdb9d3e90d1956692e4ba10ba6f77ee659e82d9))

### Performance Improvements

- **datagen**: Halve the datagen release gate's test time
  ([#3920](https://github.com/ditto-assistant/ditto-subnet/pull/3920),
  [`7efd656`](https://github.com/ditto-assistant/ditto-subnet/commit/7efd6568649c85f368e565f2f97286b6da0f37c0))


## v0.566.1 (2026-12-23)

### Bug Fixes

- **platform**: Unblock epoch ledger pinning for paused or zero-bps legacy treasury collector
  ([#3919](https://github.com/ditto-assistant/ditto-subnet/pull/3919),
  [`7df3988`](https://github.com/ditto-assistant/ditto-subnet/commit/7df3988f9a99cf35118afb4f59cc8e56b79bd3f2))


## v0.566.0 (2026-12-23)

### Features

- **platform**: Finish Cathedral eval cutover and speed up PoPI Stage-1 queue
  ([#3918](https://github.com/ditto-assistant/ditto-subnet/pull/3918),
  [`67769ba`](https://github.com/ditto-assistant/ditto-subnet/commit/67769ba21d87889a01de33e1763916205cb940d5))


## v0.565.1 (2026-12-23)

### Bug Fixes

- **cpm**: Patch transformers while preserving torch-only scoring
  ([#3916](https://github.com/ditto-assistant/ditto-subnet/pull/3916),
  [`219e20a`](https://github.com/ditto-assistant/ditto-subnet/commit/219e20a8c10caff6d3af90e273b75b59bd18ef0c))


## v0.565.0 (2026-12-23)

### Features

- **datagen**: Port Terry v8 temporalpack as Generator PoBI v20.1.0 MINOR
  ([#3915](https://github.com/ditto-assistant/ditto-subnet/pull/3915),
  [`e893423`](https://github.com/ditto-assistant/ditto-subnet/commit/e893423cea22e95bcb061f035f0d53c979d0ffe2))


## v0.564.0 (2026-12-23)

### Features

- **popi**: Add evaluation retry MCP tools and generator_semver tracking
  ([#3914](https://github.com/ditto-assistant/ditto-subnet/pull/3914),
  [`eac36ee`](https://github.com/ditto-assistant/ditto-subnet/commit/eac36eeb0772c3c6f37c48c29feced26795c4379))


## v0.563.3 (2026-12-23)

### Bug Fixes

- **platform,validator,scorer**: Eliminate dueling slice HOL blocking and slot self-isolation
  ([#3908](https://github.com/ditto-assistant/ditto-subnet/pull/3908),
  [`1385bd6`](https://github.com/ditto-assistant/ditto-subnet/commit/1385bd6dc4c51c8728151f4d4e35971d88b26df5))


## v0.563.2 (2026-12-23)

### Bug Fixes

- **popi**: Raise council max_tokens to 8192 and timeout to 120s for thinking models
  ([#3913](https://github.com/ditto-assistant/ditto-subnet/pull/3913),
  [`e8511fa`](https://github.com/ditto-assistant/ditto-subnet/commit/e8511fa7aa2f95a2f56eeee73acc30680f1b346a))


## v0.563.1 (2026-12-23)

### Bug Fixes

- **platform**: Keep expired-season below_score_floor rows demoted and unpinned
  ([#3912](https://github.com/ditto-assistant/ditto-subnet/pull/3912),
  [`9464d26`](https://github.com/ditto-assistant/ditto-subnet/commit/9464d26082147758eef458ce50706e0db5bedded))


## v0.563.0 (2026-12-23)

### Features

- **infra**: Serve Executor v6.2-9B-FP8 and DocPointer v2 0.6B on L4
  ([#3909](https://github.com/ditto-assistant/ditto-subnet/pull/3909),
  [`80655c8`](https://github.com/ditto-assistant/ditto-subnet/commit/80655c83201287f7aa8a0d314de0fbd36577e886))

- **popi**: Split security_popi bucket, council fallback, seed catalog
  ([#3911](https://github.com/ditto-assistant/ditto-subnet/pull/3911),
  [`bb57dc2`](https://github.com/ditto-assistant/ditto-subnet/commit/bb57dc234d395209bbaec6f4975c6e30b40755f3))


## v0.562.1 (2026-12-23)

### Bug Fixes

- **platform**: Unpin below_score_floor rows from owner queue slot
  ([#3910](https://github.com/ditto-assistant/ditto-subnet/pull/3910),
  [`1160410`](https://github.com/ditto-assistant/ditto-subnet/commit/11604108e0c15bb0bcd37d0e8af018719069041c))


## v0.562.0 (2026-12-23)

### Features

- **platform,backroom**: Automate PoPI council and capability upsert
  ([#3907](https://github.com/ditto-assistant/ditto-subnet/pull/3907),
  [`fa94599`](https://github.com/ditto-assistant/ditto-subnet/commit/fa94599ba92dbef8803ffaecf3a5eaba5e0ce640))


## v0.561.1 (2026-12-22)

### Bug Fixes

- **platform**: Prevent challenger queue starvation and expose queue ETA
  ([#3906](https://github.com/ditto-assistant/ditto-subnet/pull/3906),
  [`8128845`](https://github.com/ditto-assistant/ditto-subnet/commit/812884564e52db7576933a89970d0401c1ec7f4c))


## v0.561.0 (2026-12-22)

### Bug Fixes

- **platform,backroom**: Harden transcript verification and add quorum-integrity collusion telemetry
  ([#3903](https://github.com/ditto-assistant/ditto-subnet/pull/3903),
  [`35e6900`](https://github.com/ditto-assistant/ditto-subnet/commit/35e69007eebe4b1db81855bd358d8a6f9895787a))

- **validator**: Support per-validator W&B credentials and secret files
  ([#3889](https://github.com/ditto-assistant/ditto-subnet/pull/3889),
  [`24e6c82`](https://github.com/ditto-assistant/ditto-subnet/commit/24e6c823d8f3f7231bb8604dd9fbf4ac5460a3cb))

- **validator,platform,backroom**: Align transform-audit rate, expose audit telemetry, and wire
  advisory code-embedding signal
  ([#3902](https://github.com/ditto-assistant/ditto-subnet/pull/3902),
  [`cb3d39f`](https://github.com/ditto-assistant/ditto-subnet/commit/cb3d39ff2b23a699c6b54582722c1b13900dec7f))

### Chores

- **security**: Digest-pin remaining Dockerfile bases and enforce no-latest policy
  ([#3896](https://github.com/ditto-assistant/ditto-subnet/pull/3896),
  [`960f5c2`](https://github.com/ditto-assistant/ditto-subnet/commit/960f5c2fe70462b6d20086150cd4b8d1640ca65f))

### Features

- **validator**: Add compatibility-gated rootless host executor boundary
  ([#3905](https://github.com/ditto-assistant/ditto-subnet/pull/3905),
  [`57c2989`](https://github.com/ditto-assistant/ditto-subnet/commit/57c2989dae267974948994d98d88613d7103d334))


## v0.560.0 (2026-12-22)

### Bug Fixes

- **dittobench**: Add deterministic LongMemEval judge injection pre-flagging and align judge docs
  ([#3895](https://github.com/ditto-assistant/ditto-subnet/pull/3895),
  [`187015e`](https://github.com/ditto-assistant/ditto-subnet/commit/187015ea565f5fe76d790a9848d77ead43e6710e))

- **docker**: Bake numeric non-root USER and pin remaining base images by digest
  ([#3888](https://github.com/ditto-assistant/ditto-subnet/pull/3888),
  [`da9e279`](https://github.com/ditto-assistant/ditto-subnet/commit/da9e279593dcbc43cfb08888b94320c836228725))

- **platform**: Add tiered app-level rate limiting on expensive paths
  ([#3899](https://github.com/ditto-assistant/ditto-subnet/pull/3899),
  [`7a844c9`](https://github.com/ditto-assistant/ditto-subnet/commit/7a844c9f7a8affaa32f20e8714e91875d60db0a0))

- **platform**: Pin compose images, embedder revision, and enforce non-local Pylon tokens
  ([#3886](https://github.com/ditto-assistant/ditto-subnet/pull/3886),
  [`6cd8c6c`](https://github.com/ditto-assistant/ditto-subnet/commit/6cd8c6c1e25f258b80f859891bf54679c2afbe7f))

- **sandbox**: Ship default seccomp profile and AppArmor auto-detection
  ([#3904](https://github.com/ditto-assistant/ditto-subnet/pull/3904),
  [`931ef96`](https://github.com/ditto-assistant/ditto-subnet/commit/931ef96b4ede819c751e14bec95f2708791a25a2))

- **scorer**: Enforce high-entropy control auth, bind address, and no loopback bypass
  ([#3892](https://github.com/ditto-assistant/ditto-subnet/pull/3892),
  [`78c0f8e`](https://github.com/ditto-assistant/ditto-subnet/commit/78c0f8eb01446c52e72d8a9b87090c123f738835))

- **screener**: Remove rootful host Docker dependencies from screener unit and deploy scripts
  ([#3900](https://github.com/ditto-assistant/ditto-subnet/pull/3900),
  [`7a762e8`](https://github.com/ditto-assistant/ditto-subnet/commit/7a762e8e738a45217651c701ec1368ba865bb0c6))

- **screener**: Use capability-scoped tokens and file-backed signing key
  ([#3890](https://github.com/ditto-assistant/ditto-subnet/pull/3890),
  [`eb9186a`](https://github.com/ditto-assistant/ditto-subnet/commit/eb9186a2ca0ee57ee7e746264931c8eba6ff5e14))

### Chores

- **infra**: Add Vanta-required labels to GCP Compute Engine VMs (DITTO-3429)
  ([#3885](https://github.com/ditto-assistant/ditto-subnet/pull/3885),
  [`52a2683`](https://github.com/ditto-assistant/ditto-subnet/commit/52a2683877cf23fb8b906ddb974e4984858a6823))

- **platform**: Add hardened mac-runner v1.26.1 binary SHA-256 to Mac Compute allowlist
  ([#3882](https://github.com/ditto-assistant/ditto-subnet/pull/3882),
  [`a259c77`](https://github.com/ditto-assistant/ditto-subnet/commit/a259c77941c33cff104e7c2a09769f7ac894a9be))

### Features

- **platform**: Add capability-scoped screener tokens and node revocation
  ([#3901](https://github.com/ditto-assistant/ditto-subnet/pull/3901),
  [`c416a6d`](https://github.com/ditto-assistant/ditto-subnet/commit/c416a6d7ea69f2fbe9b036561326f0b17ccbf3fe))

- **platform**: Add signed actor-bound admin tokens and IP allowlist
  ([#3891](https://github.com/ditto-assistant/ditto-subnet/pull/3891),
  [`a472fb0`](https://github.com/ditto-assistant/ditto-subnet/commit/a472fb0314517b4a1a66f0e2b267084cae4dae1d))

- **platform**: Implement shadow-mode Mac Compute Incentive Mechanism v2
  ([#3884](https://github.com/ditto-assistant/ditto-subnet/pull/3884),
  [`64064dd`](https://github.com/ditto-assistant/ditto-subnet/commit/64064dd065696441f08a0590a48d656b59231c0f))


## v0.559.0 (2026-12-21)

### Chores

- **deps**: Bump actions/create-github-app-token to 3.4.0
  ([#3853](https://github.com/ditto-assistant/ditto-subnet/pull/3853),
  [`c4289e6`](https://github.com/ditto-assistant/ditto-subnet/commit/c4289e698def80d61d38f0e56205824d82d68104))

- **deps**: Bump docker to 29.10.1-cli in /services/dittobench-api
  ([#3835](https://github.com/ditto-assistant/ditto-subnet/pull/3835),
  [`074e00a`](https://github.com/ditto-assistant/ditto-subnet/commit/074e00aaa788dd985c5b2846d04212c95f7723c2))

- **deps**: Bump golang to 1.27.5-bookworm in /services/dittobench-api
  ([#3836](https://github.com/ditto-assistant/ditto-subnet/pull/3836),
  [`0a93a49`](https://github.com/ditto-assistant/ditto-subnet/commit/0a93a495aa0b26aa6b11fc70d00bee783be2e054))

- **deps**: Bump golang.org/x/crypto and golang.org/x/text in /services/dittobench-api
  ([#3838](https://github.com/ditto-assistant/ditto-subnet/pull/3838),
  [`1166848`](https://github.com/ditto-assistant/ditto-subnet/commit/11668481b782be200023d3dee824f23fbcb64915))

- **deps**: Bump node to 24.24.0-bookworm-slim in /services/dittobench-api
  ([#3834](https://github.com/ditto-assistant/ditto-subnet/pull/3834),
  [`8abda71`](https://github.com/ditto-assistant/ditto-subnet/commit/8abda715fe001c79be78707926d0fe4d530aeafd))

- **deps**: Bump python to 3.13.17-slim in /services/dittobench-api
  ([#3839](https://github.com/ditto-assistant/ditto-subnet/pull/3839),
  [`247dfbc`](https://github.com/ditto-assistant/ditto-subnet/commit/247dfbcd976e080364107e979acf1d258db2858d))

- **deps**: Bump python-minor-and-patch group in /workers/screener
  ([#3847](https://github.com/ditto-assistant/ditto-subnet/pull/3847),
  [`6991b57`](https://github.com/ditto-assistant/ditto-subnet/commit/6991b57f90dc2ac453a4518bb88ebdb84cca0d21))

- **deps**: Bump ruff to 0.17.7 in /research/dittobench-coding-datagen
  ([#3843](https://github.com/ditto-assistant/ditto-subnet/pull/3843),
  [`f72a4d1`](https://github.com/ditto-assistant/ditto-subnet/commit/f72a4d1172c8897008cfe7324552b8bb99ed143f))

- **deps**: Bump ruff to 0.17.7 in /services/screener-orchestrator
  ([#3842](https://github.com/ditto-assistant/ditto-subnet/pull/3842),
  [`dfd2047`](https://github.com/ditto-assistant/ditto-subnet/commit/dfd2047bdd9efe3c4d2d5263c4922f2b41156c84))

- **deps**: Bump rust to 1.98.1-bookworm in /services/dittobench-api
  ([#3837](https://github.com/ditto-assistant/ditto-subnet/pull/3837),
  [`3334564`](https://github.com/ditto-assistant/ditto-subnet/commit/33345643b91de5d491cf4bf88b07e99cc9589fff))

- **deps**: Bump serde and serde_json in /miners/dittobench-coding-starter-kit
  ([#3840](https://github.com/ditto-assistant/ditto-subnet/pull/3840),
  [`a3c81d9`](https://github.com/ditto-assistant/ditto-subnet/commit/a3c81d962acaedf2ee26bbc16e0d2e2d678ffc45))

- **deps**: Bump serde and serde_json in /miners/dittobench-router-starter-kit
  ([#3844](https://github.com/ditto-assistant/ditto-subnet/pull/3844),
  [`b71b680`](https://github.com/ditto-assistant/ditto-subnet/commit/b71b680b0adbfdf2ec38502224f982996bdfbb25))

- **deps**: Bump serde_json to 1.0.157 in /miners/dittobench-unified-starter-kit
  ([#3846](https://github.com/ditto-assistant/ditto-subnet/pull/3846),
  [`42daa29`](https://github.com/ditto-assistant/ditto-subnet/commit/42daa2906b58af2e0ac3210371c600ddfa349fe7))

- **deps**: Bump vitest to 5.1.2 in /apps/backroom
  ([#3856](https://github.com/ditto-assistant/ditto-subnet/pull/3856),
  [`cd60d82`](https://github.com/ditto-assistant/ditto-subnet/commit/cd60d8248dc3b224f9ba235126bad826e318cf0f))

### Features

- Add shadow-mode mac compute sub-im and popi security track
  ([#3881](https://github.com/ditto-assistant/ditto-subnet/pull/3881),
  [`7bfbd7e`](https://github.com/ditto-assistant/ditto-subnet/commit/7bfbd7e3a024b32c89f04925361b10afa02c1fd4))


## v0.558.0 (2026-12-20)

### Features

- **dashboard,cli**: Add SN118 PoPI public dashboard page and ditto popi CLI commands
  ([#3879](https://github.com/ditto-assistant/ditto-subnet/pull/3879),
  [`730126b`](https://github.com/ditto-assistant/ditto-subnet/commit/730126bc651d87077b48d04173676aac51d894fb))


## v0.557.0 (2026-12-20)

### Features

- **platform,docs**: Add PoPI multi-model council evaluator and migration runbook
  ([#3878](https://github.com/ditto-assistant/ditto-subnet/pull/3878),
  [`1798abd`](https://github.com/ditto-assistant/ditto-subnet/commit/1798abd69b802022520d694333b4a15400067b87))

### Refactoring

- **backroom**: Retire 31 more obsolete screening, v13-cohort, and legacy MCP tools
  ([#3877](https://github.com/ditto-assistant/ditto-subnet/pull/3877),
  [`66345e6`](https://github.com/ditto-assistant/ditto-subnet/commit/66345e6ede7962809bc5c27de9a60b8129aa3585))


## v0.556.0 (2026-12-20)

### Features

- **platform,backroom,validator**: Add dynamic innovation-scaled emission burn to PoPI
  ([#3876](https://github.com/ditto-assistant/ditto-subnet/pull/3876),
  [`78e8e64`](https://github.com/ditto-assistant/ditto-subnet/commit/78e8e64b3e44f438e17eb4da1e03f96b85f61e63))


## v0.555.1 (2026-12-20)

### Bug Fixes

- **datagen,scorer,platform**: Harden bench v20 realization entity rename, evidence scoping, and
  glm-5.3-flash batching ([#3873](https://github.com/ditto-assistant/ditto-subnet/pull/3873),
  [`60fb119`](https://github.com/ditto-assistant/ditto-subnet/commit/60fb11955a5e17d90ce6fd2ef9bb1f9a35912fe2))

- **platform,backroom,validator**: Address PoPI review polish findings from #3872
  ([#3874](https://github.com/ditto-assistant/ditto-subnet/pull/3874),
  [`166b263`](https://github.com/ditto-assistant/ditto-subnet/commit/166b2634adf259af40c408ac9367e85f7010bbc0))

### Refactoring

- **backroom**: Retire 16 obsolete MCP tools and cut description tokens by 42.5%
  ([#3875](https://github.com/ditto-assistant/ditto-subnet/pull/3875),
  [`6543f8a`](https://github.com/ditto-assistant/ditto-subnet/commit/6543f8a222131c16f872ac1607635292fd1f3675))


## v0.555.0 (2026-12-20)

### Features

- **platform,backroom,validator**: Implement SN118 Proof of Product Improvement (PoPI) with Backroom
  MCP migration ([#3872](https://github.com/ditto-assistant/ditto-subnet/pull/3872),
  [`0162905`](https://github.com/ditto-assistant/ditto-subnet/commit/0162905980535af74eea8552860a3092c0367ca1))

### Refactoring

- **cli,platform**: Clean up miner CLI shared helpers, subparser flags, and queue edge cases
  ([#3871](https://github.com/ditto-assistant/ditto-subnet/pull/3871),
  [`6361258`](https://github.com/ditto-assistant/ditto-subnet/commit/63612589cb24967267775396b09308b71ed1a95b))


## v0.554.0 (2026-12-20)

### Features

- **platform,cli**: Add public generator challenger queue endpoint and CLI observability commands
  ([#3870](https://github.com/ditto-assistant/ditto-subnet/pull/3870),
  [`7057594`](https://github.com/ditto-assistant/ditto-subnet/commit/7057594fa9f790659cb9e3fa1266049c36f227dc))


## v0.553.0 (2026-12-20)

### Bug Fixes

- **platform,backroom**: Make submission-fee buyback-and-burn accrual forward-only
  ([#3868](https://github.com/ditto-assistant/ditto-subnet/pull/3868),
  [`ce330f6`](https://github.com/ditto-assistant/ditto-subnet/commit/ce330f684684a3f1c463fe331ee52e3574f64e16))

### Features

- **infra**: Add VPC flow log for fast-executor VPC in aws-bootstrap (Vanta SOC 2)
  ([#3867](https://github.com/ditto-assistant/ditto-subnet/pull/3867),
  [`19788e5`](https://github.com/ditto-assistant/ditto-subnet/commit/19788e552c61778d86b5dbb44d92795f67b6ef77))

- **infra**: Fit latest-only fast-executor models on existing g6.xlarge L4
  ([#3869](https://github.com/ditto-assistant/ditto-subnet/pull/3869),
  [`51eb775`](https://github.com/ditto-assistant/ditto-subnet/commit/51eb77550c5f99826196c6630d02963885316357))


## v0.552.0 (2026-12-20)

### Documentation

- **starter-kit**: Point the live bench and rehearsal fallback at v20
  ([#3865](https://github.com/ditto-assistant/ditto-subnet/pull/3865),
  [`b5ff58e`](https://github.com/ditto-assistant/ditto-subnet/commit/b5ff58ebe10f7d8da4fb395eccc53bbfb51dcd2d))

### Features

- **platform,scorer**: Wire bench v20 realization bank, semantic decoys, and rx fallback weighting
  ([#3866](https://github.com/ditto-assistant/ditto-subnet/pull/3866),
  [`53165be`](https://github.com/ditto-assistant/ditto-subnet/commit/53165be786db4a74a2b6b4f5cf2b302b0b21e242))


## v0.551.0 (2026-12-19)

### Chores

- **gcp-platform**: Rightsize ditto-validator-prod, retire stopped dev VMs, and prune public AR
  repos ([#3863](https://github.com/ditto-assistant/ditto-subnet/pull/3863),
  [`69c2e32`](https://github.com/ditto-assistant/ditto-subnet/commit/69c2e32c819db6f4b3486f7c41c90dd8d106030d))

### Features

- **cathedral**: Add optional X-Cathedral-Team header support to eval and screener clients
  ([#3864](https://github.com/ditto-assistant/ditto-subnet/pull/3864),
  [`7b9f19d`](https://github.com/ditto-assistant/ditto-subnet/commit/7b9f19df1332c5728294f8857d6deabe7225ccb1))


## v0.550.0 (2026-12-19)

### Features

- **bench**: Support and advertise bench v20 across every layer
  ([#3861](https://github.com/ditto-assistant/ditto-subnet/pull/3861),
  [`846a06b`](https://github.com/ditto-assistant/ditto-subnet/commit/846a06b209be4060ed0df3815d98bde4841a3ae9))


## v0.549.1 (2026-12-19)

### Bug Fixes

- **platform,pylon**: Support Subtensor spec_version 600 metadata and Proxy.proxy
  ([#3862](https://github.com/ditto-assistant/ditto-subnet/pull/3862),
  [`3d659bb`](https://github.com/ditto-assistant/ditto-subnet/commit/3d659bb912f6b46536a1aa6d33693258874b9e60))


## v0.549.0 (2026-12-18)

### Documentation

- **datagen**: Verify sakura v5/v9 and live v19 top-5 audit in v20 design
  ([#3859](https://github.com/ditto-assistant/ditto-subnet/pull/3859),
  [`b165d54`](https://github.com/ditto-assistant/ditto-subnet/commit/b165d54550034960ff6cf5c4920928a443e1d410))

### Features

- **datagen**: Stage bench v20 realizer, semantic decoys, rx weights, and breakers
  ([#3860](https://github.com/ditto-assistant/ditto-subnet/pull/3860),
  [`a30c522`](https://github.com/ditto-assistant/ditto-subnet/commit/a30c52204c70ac048e381ea4339df9d30f33bd9e))


## v0.548.3 (2026-12-18)

### Bug Fixes

- **platform**: Replay superseded generator pay with the #3747 grace
  ([#3815](https://github.com/ditto-assistant/ditto-subnet/pull/3815),
  [`cc1b24a`](https://github.com/ditto-assistant/ditto-subnet/commit/cc1b24a6eb7c4fc7d0aa6425f9a67a55d277570e))


## v0.548.2 (2026-12-17)

### Bug Fixes

- **platform**: Prevent challenger queue starvation for follow-up builds
  ([#3833](https://github.com/ditto-assistant/ditto-subnet/pull/3833),
  [`ab2af38`](https://github.com/ditto-assistant/ditto-subnet/commit/ab2af3800a503435c71f2006692aba28cc4becc8))

### Chores

- **deps**: Remediate Backroom vite and semver security alerts
  ([#3832](https://github.com/ditto-assistant/ditto-subnet/pull/3832),
  [`f7899d4`](https://github.com/ditto-assistant/ditto-subnet/commit/f7899d41b218c6391b37edcab8c46d007cd6350d))


## v0.548.1 (2026-12-17)

### Bug Fixes

- **platform**: Re-seat incumbent upgrades after voided or insufficient_panel rounds
  ([#3831](https://github.com/ditto-assistant/ditto-subnet/pull/3831),
  [`f5adeb5`](https://github.com/ditto-assistant/ditto-subnet/commit/f5adeb559ab597eb1ee7d03e4fa914a0e5c68c2b))


## v0.548.0 (2026-12-16)

### Bug Fixes

- **platform**: Gate same-owner champion self-upgrades under crown_gate
  ([#3830](https://github.com/ditto-assistant/ditto-subnet/pull/3830),
  [`e568055`](https://github.com/ditto-assistant/ditto-subnet/commit/e56805541c29673181b588cb3318596b7ee587e1))

- **platform,dittobench**: Void insufficient_panel generator rounds and emit per-case round progress
  ([#3829](https://github.com/ditto-assistant/ditto-subnet/pull/3829),
  [`bbee4ac`](https://github.com/ditto-assistant/ditto-subnet/commit/bbee4acd1cf9e4fc7ca9a413d92d76aa6933ffbb))

### Features

- **infra**: Add Cathedral eval Secret Manager bindings and managed validator verifier mode
  ([#3828](https://github.com/ditto-assistant/ditto-subnet/pull/3828),
  [`8c48f6b`](https://github.com/ditto-assistant/ditto-subnet/commit/8c48f6ba97a04efd54ef4b63234f74b621bf0b20))


## v0.547.0 (2026-12-16)

### Features

- **cathedral-eval**: Cathedral eval worker and in-room scoring driver
  ([#3821](https://github.com/ditto-assistant/ditto-subnet/pull/3821),
  [`3c853e2`](https://github.com/ditto-assistant/ditto-subnet/commit/3c853e206b00753f99259d5cfd5c8ee316a4ff5c))

- **platform,backroom,dashboard**: Cathedral eval leases, attestation ingest, shadow diffs and
  cutover knob ([#3826](https://github.com/ditto-assistant/ditto-subnet/pull/3826),
  [`3fa72b7`](https://github.com/ditto-assistant/ditto-subnet/commit/3fa72b72b1d3bcccdf29f47e2cd4c127c4f77cab))


## v0.546.0 (2026-12-16)

### Features

- **platform**: Record approved SN118 alpha payouts and reconcile finalized receipts
  ([#3827](https://github.com/ditto-assistant/ditto-subnet/pull/3827),
  [`ff5044f`](https://github.com/ditto-assistant/ditto-subnet/commit/ff5044f827e1b7eaf38d1ed69a59923cfaf46efc))


## v0.545.0 (2026-12-16)

### Features

- **validator**: Verify Cathedral eval attestations and fold only verified results (protocol 38)
  ([#3820](https://github.com/ditto-assistant/ditto-subnet/pull/3820),
  [`f5c2877`](https://github.com/ditto-assistant/ditto-subnet/commit/f5c28779dc4f481eb86dbfbe3cd0caf7219b92a1))


## v0.544.0 (2026-12-16)

### Features

- **dashboard**: Browse previous benchmark scores on the leaderboard
  ([#3825](https://github.com/ditto-assistant/ditto-subnet/pull/3825),
  [`b03388b`](https://github.com/ditto-assistant/ditto-subnet/commit/b03388b285d790823d2579f1e835dbec41428935))


## v0.543.1 (2026-12-16)

### Bug Fixes

- **infra**: Refuse plain-HTTP requests to the fast executor files bucket
  ([#3823](https://github.com/ditto-assistant/ditto-subnet/pull/3823),
  [`68ea9f6`](https://github.com/ditto-assistant/ditto-subnet/commit/68ea9f66dd856bed5d6e9597e685a19d57b83f0b))

### Continuous Integration

- **release**: Push release commits with a dedicated App token [DITTO-1745]
  ([#3822](https://github.com/ditto-assistant/ditto-subnet/pull/3822),
  [`e27b816`](https://github.com/ditto-assistant/ditto-subnet/commit/e27b816aec61ceb8d9980b2014e67845d2d5150e))


## v0.543.0 (2026-12-15)

### Bug Fixes

- **platform**: Bootstrap the season duel anchor from the canonical job poll
  ([#3819](https://github.com/ditto-assistant/ditto-subnet/pull/3819),
  [`0a44bdf`](https://github.com/ditto-assistant/ditto-subnet/commit/0a44bdfe082c77421fe8f698d71076e7568ce078))

### Documentation

- **datagen**: Bench v20 un-regexable cases design and offline prototype
  ([#3818](https://github.com/ditto-assistant/ditto-subnet/pull/3818),
  [`24d9ffc`](https://github.com/ditto-assistant/ditto-subnet/commit/24d9ffc38bced4a70752d5f08645c5f76226fa42))

### Features

- **screener**: Harden Cathedral sealed builds and add Dedicated Hotel egress probe
  ([#3708](https://github.com/ditto-assistant/ditto-subnet/pull/3708),
  [`0560756`](https://github.com/ditto-assistant/ditto-subnet/commit/05607566749e1891b96e7f831ac09c8c322097fc))


## v0.542.0 (2026-12-15)

### Bug Fixes

- **hippius-probe**: Bump multidict to 6.9.1 for security alert
  ([#3763](https://github.com/ditto-assistant/ditto-subnet/pull/3763),
  [`cd75f90`](https://github.com/ditto-assistant/ditto-subnet/commit/cd75f90d3fdec65fa7a36300a4fe700747377198))

### Documentation

- **design**: Cathedral eval offload with SEV-SNP attestation and validator verification
  ([#3816](https://github.com/ditto-assistant/ditto-subnet/pull/3816),
  [`d5d85c6`](https://github.com/ditto-assistant/ditto-subnet/commit/d5d85c64956d1ef67f23a2f5a2b1f0f817e11a91))

### Features

- **cathedral-attestation**: Add the shared Cathedral eval statement and offline verifier
  ([#3817](https://github.com/ditto-assistant/ditto-subnet/pull/3817),
  [`6c97bad`](https://github.com/ditto-assistant/ditto-subnet/commit/6c97badc584f4f9968fe052a3029d7c482a9fc7c))


## v0.541.0 (2026-12-14)

### Chores

- **deps**: Bump 12 pinned GitHub Actions across workflows
  ([#3693](https://github.com/ditto-assistant/ditto-subnet/pull/3693),
  [`4858c05`](https://github.com/ditto-assistant/ditto-subnet/commit/4858c05609257e63b624a624e3932e778f9d4da9))

### Features

- **treasury**: Drain manual transfer admissions for operator standby (SN-534)
  ([#3814](https://github.com/ditto-assistant/ditto-subnet/pull/3814),
  [`96bbed2`](https://github.com/ditto-assistant/ditto-subnet/commit/96bbed28917cdd9151d75ff27aa48d8dbac24e2d))


## v0.540.1 (2026-12-13)

### Bug Fixes

- **platform,treasury**: Verify buyback burn events against Finney rounding and add non-deposit
  opt-in ([#3813](https://github.com/ditto-assistant/ditto-subnet/pull/3813),
  [`4bda589`](https://github.com/ditto-assistant/ditto-subnet/commit/4bda589f2faeb02dfe75066114f8b65a17ecc39c))


## v0.540.0 (2026-12-13)

### Features

- **infra**: Bootstrap a sealed on-demand SN118 owner delegate
  ([#3812](https://github.com/ditto-assistant/ditto-subnet/pull/3812),
  [`f4c9afe`](https://github.com/ditto-assistant/ditto-subnet/commit/f4c9afe78d6b8a10e4830db775c3b74effea29d2))

- **treasury,platform,dashboard**: Finish SN118 submission-fee buyback-and-burn runner, receipt
  verifier, and public transparency
  ([#3811](https://github.com/ditto-assistant/ditto-subnet/pull/3811),
  [`4e92cee`](https://github.com/ditto-assistant/ditto-subnet/commit/4e92cee03961e4f33c0f689e366e93a6bddf6956))


## v0.539.1 (2026-12-13)

### Bug Fixes

- **platform**: Read dueling rotation cohort before opening advances the score window (SN-467)
  ([#3810](https://github.com/ditto-assistant/ditto-subnet/pull/3810),
  [`d192a5a`](https://github.com/ditto-assistant/ditto-subnet/commit/d192a5a011c3826dd0f91b965dff4370f950c0c5))

### Documentation

- **research**: Add bench v19, memory cases, and vLLM/Ditto Router support to cmsim and cm_run
  ([#3809](https://github.com/ditto-assistant/ditto-subnet/pull/3809),
  [`3779034`](https://github.com/ditto-assistant/ditto-subnet/commit/377903444415f1a23598d93e96bdf4b811007b75))


## v0.539.0 (2026-12-13)

### Features

- **platform,backroom**: Add model_training verification lanes [DITTO-3938]
  ([#3808](https://github.com/ditto-assistant/ditto-subnet/pull/3808),
  [`94e67f5`](https://github.com/ditto-assistant/ditto-subnet/commit/94e67f5ae63bf70c7204ca9821d59ed6911b6898))


## v0.538.0 (2026-12-13)

### Documentation

- **design**: Verifiable DittoBench execution with proofs [DITTO-2543]
  ([#3431](https://github.com/ditto-assistant/ditto-subnet/pull/3431),
  [`712dafb`](https://github.com/ditto-assistant/ditto-subnet/commit/712dafb09a6e364905510c11c90506a5b33ea01e))

### Features

- **platform,backroom**: Read the run cost ceiling and its ledger spend
  ([#3658](https://github.com/ditto-assistant/ditto-subnet/pull/3658),
  [`e7669ef`](https://github.com/ditto-assistant/ditto-subnet/commit/e7669ef017a42624a9396cc649dd3f967e800028))

- **validator,platform**: Sign and verify score payout receipts
  ([#3659](https://github.com/ditto-assistant/ditto-subnet/pull/3659),
  [`73398be`](https://github.com/ditto-assistant/ditto-subnet/commit/73398bed347b01d662ccfea4c40a9d8d45e65a79))


## v0.537.0 (2026-12-13)

### Bug Fixes

- **platform**: Protect pinned oracle screened images from cleanup and fail closed
  ([#3807](https://github.com/ditto-assistant/ditto-subnet/pull/3807),
  [`4d5e594`](https://github.com/ditto-assistant/ditto-subnet/commit/4d5e594b6ab5837b02395341ccb85b96b090e9b6))

### Features

- **infra**: Upgrade fast-executor to gpu-l40s (g6e.xlarge) and deploy Executor v5.1
  ([#3806](https://github.com/ditto-assistant/ditto-subnet/pull/3806),
  [`c680753`](https://github.com/ditto-assistant/ditto-subnet/commit/c680753f9161a53825fb44b74439ed742558e6e0))


## v0.536.1 (2026-12-13)

### Bug Fixes

- **backroom**: Remediate 36 Dependabot npm security alerts
  ([#3758](https://github.com/ditto-assistant/ditto-subnet/pull/3758),
  [`e7c5968`](https://github.com/ditto-assistant/ditto-subnet/commit/e7c5968aa8a190e184989abe9a076e7fe3e5339b))

- **dashboard**: Remediate 6 vitest security alerts and sync lockfiles
  ([#3761](https://github.com/ditto-assistant/ditto-subnet/pull/3761),
  [`9252ebb`](https://github.com/ditto-assistant/ditto-subnet/commit/9252ebbfd4a5327ce2177572a84ac053bb4685b4))

- **deps**: Remediate 155 Python Dependabot security alerts
  ([#3760](https://github.com/ditto-assistant/ditto-subnet/pull/3760),
  [`dbae762`](https://github.com/ditto-assistant/ditto-subnet/commit/dbae76263a0d85c580410cc89a742aac583c5276))

- **miners**: Bump rustls to 0.23.46 across starter kits
  ([#3762](https://github.com/ditto-assistant/ditto-subnet/pull/3762),
  [`1a7b8ab`](https://github.com/ditto-assistant/ditto-subnet/commit/1a7b8ab4d55682e3837739d52ed1375c0ee4af38))

- **model-relay**: Bump klauspost/compress and cel-go for security advisories
  ([#3757](https://github.com/ditto-assistant/ditto-subnet/pull/3757),
  [`11ac3dc`](https://github.com/ditto-assistant/ditto-subnet/commit/11ac3dcee4fbff06f3100d33b417f74126544ad5))

- **openclaw**: Bump minimatch 11.0.8 → 11.0.10 (GHSA-3924-r96c-gp9w)
  ([#3764](https://github.com/ditto-assistant/ditto-subnet/pull/3764),
  [`fa04e36`](https://github.com/ditto-assistant/ditto-subnet/commit/fa04e36bec08c910d62265fb7a4cb6b57af8723d))

- **openclaw**: Remediate 70 Dependabot npm security alerts
  ([#3759](https://github.com/ditto-assistant/ditto-subnet/pull/3759),
  [`a76fb28`](https://github.com/ditto-assistant/ditto-subnet/commit/a76fb28e611e53c337eed5730b279717b00dc47d))

### Chores

- **dashboard**: Upgrade oxlint, solid-js, vite, jsdom and sync lockfiles
  ([#3805](https://github.com/ditto-assistant/ditto-subnet/pull/3805),
  [`3fb3729`](https://github.com/ditto-assistant/ditto-subnet/commit/3fb37298f9382c6ea18a4aae8b9273335f7f576e))

- **deps**: Add 7-day cooldown, grouping, uv, and missing ecosystems to dependabot.yml
  ([#3765](https://github.com/ditto-assistant/ditto-subnet/pull/3765),
  [`aa0a162`](https://github.com/ditto-assistant/ditto-subnet/commit/aa0a162b90ab1d7c05d100ec6bb029e5376becc0))

- **deps**: Bump alpine from 3.22 to 3.25 in /services/dittobench-api
  ([#3770](https://github.com/ditto-assistant/ditto-subnet/pull/3770),
  [`edeaa84`](https://github.com/ditto-assistant/ditto-subnet/commit/edeaa84bd9980cc2c2b0c27634e5684382c38f2e))

- **deps**: Bump cryptography from 50.0.1 to 51.0.1 in /workers/screener
  ([#3792](https://github.com/ditto-assistant/ditto-subnet/pull/3792),
  [`1fc76a8`](https://github.com/ditto-assistant/ditto-subnet/commit/1fc76a8dee0aa622fb70e187ee7b6ef931c91e65))

- **deps**: Bump cryptography from 50.0.2 to 51.0.1 in /apps/platform
  ([#3798](https://github.com/ditto-assistant/ditto-subnet/pull/3798),
  [`ff4f756`](https://github.com/ditto-assistant/ditto-subnet/commit/ff4f7567c23e62cc821df3579175cfb3d22823b5))

- **deps**: Bump distroless/static digest in /services/dittobench-api
  ([#3771](https://github.com/ditto-assistant/ditto-subnet/pull/3771),
  [`3982962`](https://github.com/ditto-assistant/ditto-subnet/commit/398296268dbe5c87ad17bf062849b86858bd2428))

- **deps**: Bump docker digest for 29.9.3-cli in /services/dittobench-api
  ([#3766](https://github.com/ditto-assistant/ditto-subnet/pull/3766),
  [`f7f97d7`](https://github.com/ditto-assistant/ditto-subnet/commit/f7f97d76d672d72a2c4a3e7acfe8560b31f09792))

- **deps**: Bump github.com/mr-tron/base58 from 1.3.0 to 1.3.1 in /services/dittobench-api
  ([#3686](https://github.com/ditto-assistant/ditto-subnet/pull/3686),
  [`41ad47b`](https://github.com/ditto-assistant/ditto-subnet/commit/41ad47b774112310eb4d785e627205e62318a984))

- **deps**: Bump golang from 1.27.3-alpine to 1.27.4-alpine in /services/dittobench-api
  ([#3769](https://github.com/ditto-assistant/ditto-subnet/pull/3769),
  [`cbfb624`](https://github.com/ditto-assistant/ditto-subnet/commit/cbfb624edf8777deb15fe62d2840522d59b54936))

- **deps**: Bump golang.org/x/crypto from 0.59.0 to 0.60.0 in /services/dittobench-api
  ([#3738](https://github.com/ditto-assistant/ditto-subnet/pull/3738),
  [`d0fe95e`](https://github.com/ditto-assistant/ditto-subnet/commit/d0fe95e7ace26b3847686aa04463557d169a03fb))

- **deps**: Bump golang.org/x/sys from 0.50.0 to 0.51.0 in /services/dittobench-api
  ([#3739](https://github.com/ditto-assistant/ditto-subnet/pull/3739),
  [`3346cce`](https://github.com/ditto-assistant/ditto-subnet/commit/3346ccea773a13b53c1db9fceeaab43d150f4d1e))

- **deps**: Bump huggingface/text-embeddings-inference from cpu-1.10.0 to cpu-1.10.1 in
  /apps/platform/docker/embedder
  ([#3691](https://github.com/ditto-assistant/ditto-subnet/pull/3691),
  [`91fc894`](https://github.com/ditto-assistant/ditto-subnet/commit/91fc894eae2d93b3f7aa96c10b3ba4a28d8b2cbc))

- **deps**: Bump lucide-react from 0.545.0 to 1.88.0 in /apps/backroom
  ([#3803](https://github.com/ditto-assistant/ditto-subnet/pull/3803),
  [`aa972cb`](https://github.com/ditto-assistant/ditto-subnet/commit/aa972cb34c7efcc7296b622c32fab43a5b3e6170))

- **deps**: Bump pydantic from 2.13.4 to 2.14.4 in /packages/ditto-screening-protocol
  ([#3772](https://github.com/ditto-assistant/ditto-subnet/pull/3772),
  [`01fc171`](https://github.com/ditto-assistant/ditto-subnet/commit/01fc1712f33ea016235e45c16b1e0424b2508dca))

- **deps**: Bump python:3.11-slim digest in /apps/platform/docker/embedder
  ([#3767](https://github.com/ditto-assistant/ditto-subnet/pull/3767),
  [`32b6cb1`](https://github.com/ditto-assistant/ditto-subnet/commit/32b6cb1445480903ffecd517be2fcf49e47c7e00))

- **deps**: Bump python:3.12-slim digest in /workers/screener
  ([#3768](https://github.com/ditto-assistant/ditto-subnet/pull/3768),
  [`36c4df4`](https://github.com/ditto-assistant/ditto-subnet/commit/36c4df4325bd0e4442a67cb7929d8cda873321bd))

- **deps**: Bump the cargo-minor-and-patch group in /miners/dittobench-coding-starter-kit with 5
  updates ([#3777](https://github.com/ditto-assistant/ditto-subnet/pull/3777),
  [`1d98a15`](https://github.com/ditto-assistant/ditto-subnet/commit/1d98a15dad912fbe13ea53ab0ff0d61f340ddd87))

- **deps**: Bump the cargo-minor-and-patch group in /miners/dittobench-router-starter-kit with 5
  updates ([#3773](https://github.com/ditto-assistant/ditto-subnet/pull/3773),
  [`0ebfa80`](https://github.com/ditto-assistant/ditto-subnet/commit/0ebfa80c77105b40f707c9eb1c701f4dfc0ede6c))

- **deps**: Bump the cargo-minor-and-patch group in /miners/dittobench-unified-starter-kit with 4
  updates ([#3774](https://github.com/ditto-assistant/ditto-subnet/pull/3774),
  [`ee35092`](https://github.com/ditto-assistant/ditto-subnet/commit/ee350920f628ee6e8f807f99e10632f1c6745dea))

- **deps**: Bump the go-minor-and-patch group in /services/model-relay with 6 updates
  ([#3778](https://github.com/ditto-assistant/ditto-subnet/pull/3778),
  [`879b966`](https://github.com/ditto-assistant/ditto-subnet/commit/879b9668a2a1fb7a07fa2d30aeda3d1db4222d61))

- **deps**: Bump the python-minor-and-patch group in /workers/screener with 12 updates
  ([#3790](https://github.com/ditto-assistant/ditto-subnet/pull/3790),
  [`0f8eedb`](https://github.com/ditto-assistant/ditto-subnet/commit/0f8eedb0654e246d8a03692b0ae64ac9a7e068fb))

- **deps-dev**: Bump @faircopy/astro from 1.27.3 to 1.28.0 in /apps/platform
  ([#3741](https://github.com/ditto-assistant/ditto-subnet/pull/3741),
  [`f05db49`](https://github.com/ditto-assistant/ditto-subnet/commit/f05db492aa0eb3ba059503628da11bc1d7b9e0f1))

- **deps-dev**: Bump @types/node from 22.20.1 to 26.6.11 in /apps/backroom
  ([#3801](https://github.com/ditto-assistant/ditto-subnet/pull/3801),
  [`ae8aba3`](https://github.com/ditto-assistant/ditto-subnet/commit/ae8aba3c1ac370aa6da7ee2663635d649ddda979))

- **deps-dev**: Bump faircopy from 1.27.3 to 1.28.0 in /apps/platform
  ([#3740](https://github.com/ditto-assistant/ditto-subnet/pull/3740),
  [`d36ffa8`](https://github.com/ditto-assistant/ditto-subnet/commit/d36ffa835a23c13acff559e38034d83325787e21))

- **deps-dev**: Bump jsdom from 28.1.0 to 31.0.1 in /apps/backroom
  ([#3804](https://github.com/ditto-assistant/ditto-subnet/pull/3804),
  [`6d69b67`](https://github.com/ditto-assistant/ditto-subnet/commit/6d69b67d4729720035e4a3ba2ef0f5fa0aac0683))

- **deps-dev**: Bump the python-minor-and-patch group in /research/dittobench-coding-datagen with 3
  updates ([#3784](https://github.com/ditto-assistant/ditto-subnet/pull/3784),
  [`fedeaf1`](https://github.com/ditto-assistant/ditto-subnet/commit/fedeaf1c055f20920321bb9534e025d9d6f9c060))

- **deps-dev**: Bump the python-minor-and-patch group in /services/screener-orchestrator with 4
  updates ([#3781](https://github.com/ditto-assistant/ditto-subnet/pull/3781),
  [`1f1e516`](https://github.com/ditto-assistant/ditto-subnet/commit/1f1e5169e809a7ab4a01db7bab1f0bcfe93d3c7e))


## v0.536.0 (2026-12-13)

### Features

- **platform,backroom**: Add Backroom-controllable submission-fee buyback-and-burn policy and ledger
  ([#3756](https://github.com/ditto-assistant/ditto-subnet/pull/3756),
  [`83b8ec4`](https://github.com/ditto-assistant/ditto-subnet/commit/83b8ec4f0bbdbe34537fc556884455f2ecd83bef))

- **platform,validator,backroom**: Add shadow model_training competition (data + declarative recipes
  + verified weights) ([#3753](https://github.com/ditto-assistant/ditto-subnet/pull/3753),
  [`aac5c5f`](https://github.com/ditto-assistant/ditto-subnet/commit/aac5c5f13f3b7daa8bccb20d3fb165ea56680391))

### Performance Improvements

- **platform**: Skip priority floor ledger fold in issue_ticket when queue is empty
  ([#3755](https://github.com/ditto-assistant/ditto-subnet/pull/3755),
  [`3efd615`](https://github.com/ditto-assistant/ditto-subnet/commit/3efd615c47e2eb4ce1489b881e521d195943cece))


## v0.535.0 (2026-12-13)

### Features

- **platform**: Monitor inference demand and simulate Gamma routes with SN91
  ([#3754](https://github.com/ditto-assistant/ditto-subnet/pull/3754),
  [`cdb0f0c`](https://github.com/ditto-assistant/ditto-subnet/commit/cdb0f0cdd2b2e36d60ce9f1cbababc440a14ec66))


## v0.534.4 (2026-12-13)

### Bug Fixes

- **platform**: Withdraw lexical copy holds covered by public-release overlap
  ([#3751](https://github.com/ditto-assistant/ditto-subnet/pull/3751),
  [`168a74c`](https://github.com/ditto-assistant/ditto-subnet/commit/168a74c2f9facaa063a60625fbfc581e256a1057))

### Performance Improvements

- **platform**: Index retest audit probes and skip terminal retests in allocator
  ([#3752](https://github.com/ditto-assistant/ditto-subnet/pull/3752),
  [`d362a42`](https://github.com/ditto-assistant/ditto-subnet/commit/d362a42fe42b795f31d10196dacdb8dba48eb8c6))


## v0.534.3 (2026-12-12)

### Bug Fixes

- **validator**: Keep round and confirmation lanes running during job 503 deferral
  ([#3749](https://github.com/ditto-assistant/ditto-subnet/pull/3749),
  [`5165984`](https://github.com/ditto-assistant/ditto-subnet/commit/516598400ee92bff21717bea18d8e7395d3a13c7))


## v0.534.2 (2026-12-12)

### Bug Fixes

- **platform,backroom**: Prioritize season duel slices and fix allocator lock storm
  ([#3750](https://github.com/ditto-assistant/ditto-subnet/pull/3750),
  [`b8be629`](https://github.com/ditto-assistant/ditto-subnet/commit/b8be629e02add91e069e812fa60f542eab5a68b8))


## v0.534.1 (2026-12-12)

### Bug Fixes

- **platform,backroom**: Support seed_chat request_kind in inference observability and failure
  taxonomy ([#3748](https://github.com/ditto-assistant/ditto-subnet/pull/3748),
  [`7dac1ed`](https://github.com/ditto-assistant/ditto-subnet/commit/7dac1edcf3403b59bc224f6b5d9b6312457c1328))


## v0.534.0 (2026-12-11)

### Bug Fixes

- **generator**: Bound superseded generator ledger grace to direct single-round upgrades
  ([#3747](https://github.com/ditto-assistant/ditto-subnet/pull/3747),
  [`97ae432`](https://github.com/ditto-assistant/ditto-subnet/commit/97ae43285ff7e2361a995500dbd943d8ef931912))

### Features

- **backroom**: Add subnet watcher helpers and event log
  ([#3737](https://github.com/ditto-assistant/ditto-subnet/pull/3737),
  [`f1447d6`](https://github.com/ditto-assistant/ditto-subnet/commit/f1447d697e93e909f455eb83522c2de5a4bf3996))


## v0.533.2 (2026-12-11)

### Bug Fixes

- **platform**: Bound anonymous public reads so they cannot exhaust the DB pool
  ([#3744](https://github.com/ditto-assistant/ditto-subnet/pull/3744),
  [`9e80e6f`](https://github.com/ditto-assistant/ditto-subnet/commit/9e80e6fdacbc14898a02a3e101303712d6ff916b))


## v0.533.1 (2026-12-11)

### Performance Improvements

- **platform**: Replay generator payments from a durable watermark
  ([#3746](https://github.com/ditto-assistant/ditto-subnet/pull/3746),
  [`b6944b2`](https://github.com/ditto-assistant/ditto-subnet/commit/b6944b2d6fdcf23287ac0814af2ff735bc96da74))


## v0.533.0 (2026-12-11)

### Bug Fixes

- **backroom**: Page get_generator_round_dataset by byte offset
  ([#3735](https://github.com/ditto-assistant/ditto-subnet/pull/3735),
  [`7fa05e9`](https://github.com/ditto-assistant/ditto-subnet/commit/7fa05e9a7fdf62a6b40e4a9836961b6519b534d7))

- **generator-frontier**: Give the frontier oracle the panel's full memory
  ([#3736](https://github.com/ditto-assistant/ditto-subnet/pull/3736),
  [`534344f`](https://github.com/ditto-assistant/ditto-subnet/commit/534344fc7b0e3ae3786f79882bc38263d9c3a0d5))

### Features

- **platform**: Release paid generators' source after the embargo, not only pinned ones
  ([#3745](https://github.com/ditto-assistant/ditto-subnet/pull/3745),
  [`a1eebb6`](https://github.com/ditto-assistant/ditto-subnet/commit/a1eebb695d933e27403525ba8c8ae88a6999c45a))


## v0.532.0 (2026-12-10)

### Bug Fixes

- **platform**: Redirect legacy public dashboard pages
  ([#3734](https://github.com/ditto-assistant/ditto-subnet/pull/3734),
  [`e8c6b86`](https://github.com/ditto-assistant/ditto-subnet/commit/e8c6b861637f64519013a80489579796f0f19ea0))

### Features

- **bounty**: Support Ditto credits payouts via linked Ditto accounts
  ([#3733](https://github.com/ditto-assistant/ditto-subnet/pull/3733),
  [`35e8fe5`](https://github.com/ditto-assistant/ditto-subnet/commit/35e8fe5f785b10f32c52bf23e239dcfc914c1876))


## v0.531.0 (2026-12-09)

### Features

- **dashboard**: Link Ditto coldkeys and show live bounty funding
  ([#3680](https://github.com/ditto-assistant/ditto-subnet/pull/3680),
  [`a82a757`](https://github.com/ditto-assistant/ditto-subnet/commit/a82a757e02cb9427fe9816a5c6fd56abd80aa2b7))

- **platform,backroom**: Add Ditto link admin read and swap hardening
  ([#3732](https://github.com/ditto-assistant/ditto-subnet/pull/3732),
  [`31ebd1c`](https://github.com/ditto-assistant/ditto-subnet/commit/31ebd1ce23b884d83d32befa8032b30d2db5e6fc))


## v0.530.0 (2026-12-09)

### Bug Fixes

- **platform**: Fix source release quorum and pending receipt timeout
  ([#3731](https://github.com/ditto-assistant/ditto-subnet/pull/3731),
  [`a4c79c9`](https://github.com/ditto-assistant/ditto-subnet/commit/a4c79c908cbe7d9948f24120aeb32ef61954db4e))

### Features

- **platform,dashboard**: Flag a paused source-release pipeline
  ([#3697](https://github.com/ditto-assistant/ditto-subnet/pull/3697),
  [`5add5b3`](https://github.com/ditto-assistant/ditto-subnet/commit/5add5b33ee7723fb7382bbbb67988631642d04b8))


## v0.529.0 (2026-12-08)

### Bug Fixes

- **dueling**: Release generator sources on first-season embargo
  ([#3729](https://github.com/ditto-assistant/ditto-subnet/pull/3729),
  [`fad81aa`](https://github.com/ditto-assistant/ditto-subnet/commit/fad81aa5c59df86b9e1bb0c8d6e3cad89df7cb10))

- **scorer**: Drop timed-out tool cases and identity placeholder at v20
  ([#3695](https://github.com/ditto-assistant/ditto-subnet/pull/3695),
  [`2abf770`](https://github.com/ditto-assistant/ditto-subnet/commit/2abf77004fc0f9cf4e3a5ba6643cbddd043346dd))

- **starter-kit**: Match the validator's claim-span normaliser in local gate replay
  ([#2837](https://github.com/ditto-assistant/ditto-subnet/pull/2837),
  [`a5d0477`](https://github.com/ditto-assistant/ditto-subnet/commit/a5d04774ecd30847aa804d3c82e313946f40afa2))

### Features

- **platform,backroom**: Flag slow and lease-dropping validators
  ([#3696](https://github.com/ditto-assistant/ditto-subnet/pull/3696),
  [`b76fc4c`](https://github.com/ditto-assistant/ditto-subnet/commit/b76fc4ce0451081d4338a010e684d8faf9e6adc4))


## v0.528.5 (2026-12-08)

### Bug Fixes

- **dueling**: Refresh expired-season scores when an agent finalizes across a 3-season gap
  ([#3728](https://github.com/ditto-assistant/ditto-subnet/pull/3728),
  [`861e7d8`](https://github.com/ditto-assistant/ditto-subnet/commit/861e7d8be738dec7bf2eb6b64e1991fe4f987ef2))


## v0.528.4 (2026-12-08)

### Performance Improvements

- **dueling**: Pre-skip promoted pending rotation slices and make priority promotion atomic
  ([#3727](https://github.com/ditto-assistant/ditto-subnet/pull/3727),
  [`0487540`](https://github.com/ditto-assistant/ditto-subnet/commit/0487540d72585e2ad0ba272b65e08420da238135))


## v0.528.3 (2026-12-08)

### Bug Fixes

- **dueling**: Prioritize live slice leases, eliminate rotation head-of-line blocking, and prewarm
  rotation retests ([#3726](https://github.com/ditto-assistant/ditto-subnet/pull/3726),
  [`74b30a2`](https://github.com/ditto-assistant/ditto-subnet/commit/74b30a2f8796da035f691b0de3e167c7baf7daaf))

### Performance Improvements

- **aws-fast-executor**: Enable vLLM Triton GatedDeltaNet kernel in CPM server
  ([#3725](https://github.com/ditto-assistant/ditto-subnet/pull/3725),
  [`227b79c`](https://github.com/ditto-assistant/ditto-subnet/commit/227b79c815b32d16fb52c2964e8a20dadb34e695))


## v0.528.2 (2026-12-08)

### Bug Fixes

- **dueling**: Eliminate 26x pack-validation bottleneck, closed-season slice deadlock, and
  empty-board rotation ([#3724](https://github.com/ditto-assistant/ditto-subnet/pull/3724),
  [`e9ffbdc`](https://github.com/ditto-assistant/ditto-subnet/commit/e9ffbdc6943402588e5c0e0b7918e0091deb46e1))


## v0.528.1 (2026-12-07)

### Performance Improvements

- **scoring**: Parallelize challenge-scorer and pre-warm dueling slices
  ([#3720](https://github.com/ditto-assistant/ditto-subnet/pull/3720),
  [`6729517`](https://github.com/ditto-assistant/ditto-subnet/commit/672951724613a596d74bbecd2d67fb7c611c0513))


## v0.528.0 (2026-12-07)

### Bug Fixes

- **challenge**: Disable HTML escaping in dataset encoding and restore v13 contract vector tests
  ([#3719](https://github.com/ditto-assistant/ditto-subnet/pull/3719),
  [`145075b`](https://github.com/ditto-assistant/ditto-subnet/commit/145075bd3a72fa30b15f0b95f6ce6a5b30c76168))

### Chores

- **tests**: Prune redundant and dead tests across subnet suites
  ([#3718](https://github.com/ditto-assistant/ditto-subnet/pull/3718),
  [`7be875d`](https://github.com/ditto-assistant/ditto-subnet/commit/7be875d5b1389ceb7bd43d216b1b91959a776d5c))

### Features

- **aws-fast-executor**: Upgrade CPM span packer to v2-r16-warm
  ([#3717](https://github.com/ditto-assistant/ditto-subnet/pull/3717),
  [`b7a94ba`](https://github.com/ditto-assistant/ditto-subnet/commit/b7a94baa0294b6a68756791214fa1d595dba26a5))


## v0.527.0 (2026-12-05)

### Bug Fixes

- **screener**: Retry transient Platform faults on post-claim artifact, lineage, revision, and
  receipt calls ([#3707](https://github.com/ditto-assistant/ditto-subnet/pull/3707),
  [`7228644`](https://github.com/ditto-assistant/ditto-subnet/commit/7228644116915775beb4829bed4d8cfc5fe9cbf5))

### Features

- **infra**: Serve DocPointer v2 (4B) and Tools Head v2 (0.6B) on aws-fast-executor
  ([#3706](https://github.com/ditto-assistant/ditto-subnet/pull/3706),
  [`7b84ab1`](https://github.com/ditto-assistant/ditto-subnet/commit/7b84ab1e78788b8649f25c2856770e5b07280f6e))


## v0.526.2 (2026-12-05)

### Bug Fixes

- **platform**: Prefer ready dueling slices in active and fresh queue dispatch
  ([#3704](https://github.com/ditto-assistant/ditto-subnet/pull/3704),
  [`30de652`](https://github.com/ditto-assistant/ditto-subnet/commit/30de65230c139a79f8c195f4bff016ff8f52b373))

### Documentation

- Add SN118 product-harvest Wave 3 addendum (2026-12-05)
  ([#3705](https://github.com/ditto-assistant/ditto-subnet/pull/3705),
  [`895cc31`](https://github.com/ditto-assistant/ditto-subnet/commit/895cc31b5402963842c1398b8cdb7b455ef22132))


## v0.526.1 (2026-12-05)

### Bug Fixes

- **platform**: Coalesce efficiency watermark checks, fix multi-era transcript 500, and prefer ready
  dueling slices ([#3703](https://github.com/ditto-assistant/ditto-subnet/pull/3703),
  [`5a6c7e7`](https://github.com/ditto-assistant/ditto-subnet/commit/5a6c7e7f0e4172de23cf09aa1eb97d310be6a7e7))


## v0.526.0 (2026-12-05)

### Documentation

- **research**: Add SN118 local-model product bridge contract [DITTO-3569]
  ([#3701](https://github.com/ditto-assistant/ditto-subnet/pull/3701),
  [`8dbfd79`](https://github.com/ditto-assistant/ditto-subnet/commit/8dbfd799c773007d9eefeee55cec53ee56b52985))

### Features

- **inference**: Add miner-billed POST /seed via linked Ditto credits (SN-508)
  ([#3702](https://github.com/ditto-assistant/ditto-subnet/pull/3702),
  [`51f13e7`](https://github.com/ditto-assistant/ditto-subnet/commit/51f13e78c522d503faa74f243164f3e3a58a569d))


## v0.525.3 (2026-12-05)

### Bug Fixes

- **platform**: Preview validator queue against open rollout desired version instead of active
  version ([#3700](https://github.com/ditto-assistant/ditto-subnet/pull/3700),
  [`7c964aa`](https://github.com/ditto-assistant/ditto-subnet/commit/7c964aadec45aac59d88c5b3817cf5c6b21486e2))


## v0.525.2 (2026-12-05)

### Bug Fixes

- **backroom,platform**: Preserve dueling_season in rollout control schema and prioritize public
  default generator qualification
  ([#3699](https://github.com/ditto-assistant/ditto-subnet/pull/3699),
  [`d65911e`](https://github.com/ditto-assistant/ditto-subnet/commit/d65911e1a94a3543a36989fc518b1ef566f7420a))


## v0.525.1 (2026-12-05)

### Bug Fixes

- **platform,backroom**: Fail fast on dueling leases before dataset generation and accept v14
  verification receipts ([#3698](https://github.com/ditto-assistant/ditto-subnet/pull/3698),
  [`510456c`](https://github.com/ditto-assistant/ditto-subnet/commit/510456c9eb8cc5cb8730024a084ab85f2e596e5a))


## v0.525.0 (2026-12-04)

### Bug Fixes

- **infra**: Doc pointer review follow-ups
  ([#3682](https://github.com/ditto-assistant/ditto-subnet/pull/3682),
  [`9224683`](https://github.com/ditto-assistant/ditto-subnet/commit/9224683fc2b2b69cfc991d6538ebb162d1dc8cd8))

### Chores

- **infra**: Clear fast executor termination protection for its replacement
  ([#3683](https://github.com/ditto-assistant/ditto-subnet/pull/3683),
  [`e56eb85`](https://github.com/ditto-assistant/ditto-subnet/commit/e56eb8561224253d27aadbaf0c6cc2cf07fd1f5b))

- **infra**: Take the fast executor down for its doc pointer replacement
  ([#3684](https://github.com/ditto-assistant/ditto-subnet/pull/3684),
  [`801eeae`](https://github.com/ditto-assistant/ditto-subnet/commit/801eeaeee51abe8366a8a96a7c45da43833b3058))

### Features

- **infra**: Bring the fast executor back with the doc pointer server
  ([#3685](https://github.com/ditto-assistant/ditto-subnet/pull/3685),
  [`08e3fae`](https://github.com/ditto-assistant/ditto-subnet/commit/08e3faea6e5644cd909f2f612aedfe7dda91277b))

- **infra**: Serve the doc pointer encoders on the fast executor and pull models anonymously
  ([#3681](https://github.com/ditto-assistant/ditto-subnet/pull/3681),
  [`f350fc5`](https://github.com/ditto-assistant/ditto-subnet/commit/f350fc5b798a6a7e110e34045f48b030f3f925b3))

- **platform,backroom**: Dry-run SN117 gamma-route reserve controller
  ([#3694](https://github.com/ditto-assistant/ditto-subnet/pull/3694),
  [`67610c8`](https://github.com/ditto-assistant/ditto-subnet/commit/67610c8ab0c942ebbb87055e5683e0ddb415e2a7))


## v0.524.0 (2026-12-03)

### Features

- **platform,backroom**: Bounded re-selection for broken-oracle datasets
  ([#3679](https://github.com/ditto-assistant/ditto-subnet/pull/3679),
  [`89116dd`](https://github.com/ditto-assistant/ditto-subnet/commit/89116ddd741ea3b2074949a79097737ecc151fab))


## v0.523.2 (2026-12-03)

### Bug Fixes

- **screener,platform,backroom**: Auto-retry executor isolation failures
  ([#3677](https://github.com/ditto-assistant/ditto-subnet/pull/3677),
  [`ae861ef`](https://github.com/ditto-assistant/ditto-subnet/commit/ae861ef0bd377ab4b134bf541dd45fda33172550))


## v0.523.1 (2026-12-02)

### Bug Fixes

- **platform**: Exempt continuous same-lineage submissions in copy gate
  ([#3678](https://github.com/ditto-assistant/ditto-subnet/pull/3678),
  [`2360da4`](https://github.com/ditto-assistant/ditto-subnet/commit/2360da4ec29d8a91c21b3d203e98c731dad87dce))


## v0.523.0 (2026-12-02)

### Features

- **platform,backroom**: Add generator copy hold and fetch audit
  ([#3676](https://github.com/ditto-assistant/ditto-subnet/pull/3676),
  [`bf18505`](https://github.com/ditto-assistant/ditto-subnet/commit/bf18505469c75ef8a076f8daf7f4d2c3ce368da1))

- **platform,backroom,relay,cli**: Finish live bounty funding and coldkey Ditto OAuth linking
  ([#3673](https://github.com/ditto-assistant/ditto-subnet/pull/3673),
  [`9d1bd94`](https://github.com/ditto-assistant/ditto-subnet/commit/9d1bd94bc5890fdabf6334b8d7a3200f54c1b0c4))


## v0.522.0 (2026-12-02)

### Features

- **platform,backroom**: Add signed first-seen commitment log (SN-521)
  ([#3675](https://github.com/ditto-assistant/ditto-subnet/pull/3675),
  [`6b56599`](https://github.com/ditto-assistant/ditto-subnet/commit/6b56599c553d4b78fcf765b5743ad7b854ece4e3))


## v0.521.0 (2026-12-02)

### Features

- **platform,backroom**: Gate validator source tarballs behind flag
  ([#3674](https://github.com/ditto-assistant/ditto-subnet/pull/3674),
  [`b15d797`](https://github.com/ditto-assistant/ditto-subnet/commit/b15d79790a82839f45ee19ea69e1f7f18f00717b))


## v0.520.1 (2026-12-02)

### Bug Fixes

- **scorer**: Clean up isolated networks on Docker 29 CLI and classify pool exhaustion as infra
  ([#3671](https://github.com/ditto-assistant/ditto-subnet/pull/3671),
  [`e8a3f99`](https://github.com/ditto-assistant/ditto-subnet/commit/e8a3f992a863fdd24c0697e2b93ec04a2ab00316))


## v0.520.0 (2026-12-02)

### Bug Fixes

- **infra**: Let the CI role launch the fast executor into its network
  ([#3664](https://github.com/ditto-assistant/ditto-subnet/pull/3664),
  [`df1451d`](https://github.com/ditto-assistant/ditto-subnet/commit/df1451dbd74944d3ab4b20f8f9ade3b602589204))

- **infra**: Move the fast executor's ci grants into a managed policy
  ([#3662](https://github.com/ditto-assistant/ditto-subnet/pull/3662),
  [`6534727`](https://github.com/ditto-assistant/ditto-subnet/commit/6534727ee9c242d6d532aedd1ef51dea18bb9c7f))

- **screener,platform**: Gate rootless wake and copy-gate direction
  ([#3670](https://github.com/ditto-assistant/ditto-subnet/pull/3670),
  [`ffd698e`](https://github.com/ditto-assistant/ditto-subnet/commit/ffd698e5083395174277291011de9dded8e25916))

### Chores

- **infra**: Take the fast executor down for its replacement
  ([#3667](https://github.com/ditto-assistant/ditto-subnet/pull/3667),
  [`8a78467`](https://github.com/ditto-assistant/ditto-subnet/commit/8a78467230ccfc332ba41cd08afecac68b5e5c44))

### Documentation

- **research**: CPM scorer on Bittensor compute, and open questions for ML review
  ([#3583](https://github.com/ditto-assistant/ditto-subnet/pull/3583),
  [`89c4aaf`](https://github.com/ditto-assistant/ditto-subnet/commit/89c4aaf75f53ce73be35c6d0b7edf0947f07f4ae))

- **research**: Draft CPM v2 span extraction with Mac mini PoCs
  ([#3607](https://github.com/ditto-assistant/ditto-subnet/pull/3607),
  [`752fa94`](https://github.com/ditto-assistant/ditto-subnet/commit/752fa94b2ea0def4cbafa8f30834d169f34684f9))

- **research**: Recall decoding for the CPM span model (span-v2.md §14)
  ([#3657](https://github.com/ditto-assistant/ditto-subnet/pull/3657),
  [`ba3ce3e`](https://github.com/ditto-assistant/ditto-subnet/commit/ba3ce3e436a79259c3dac23afedddc1a90c83f47))

- **research**: Run the executor, tools head and CPM locally on a Mac
  ([#3656](https://github.com/ditto-assistant/ditto-subnet/pull/3656),
  [`763c0d4`](https://github.com/ditto-assistant/ditto-subnet/commit/763c0d44c7c401977768acd0be548b7e4a5a9879))

### Features

- **infra**: Add an inert aws gpu stack that serves the fast executor, tools head and shadow cpm
  packer over https ([#3647](https://github.com/ditto-assistant/ditto-subnet/pull/3647),
  [`301b329`](https://github.com/ditto-assistant/ditto-subnet/commit/301b329eb2e1655ff66baaac76a5ef8f2c85aafb))

- **infra**: Bring the fast executor back with prompt-cache reporting
  ([#3668](https://github.com/ditto-assistant/ditto-subnet/pull/3668),
  [`36d4388`](https://github.com/ditto-assistant/ditto-subnet/commit/36d4388370db4eb843b8c0384f1de0d04b2490ab))

- **infra**: Create the fast executor's secret containers (phase 1)
  ([#3661](https://github.com/ditto-assistant/ditto-subnet/pull/3661),
  [`6c13418`](https://github.com/ditto-assistant/ditto-subnet/commit/6c134181426e0f25c63fbe28596b8e822eb72139))

- **infra**: Give the fast executor a stable Elastic IP
  ([#3669](https://github.com/ditto-assistant/ditto-subnet/pull/3669),
  [`374d422`](https://github.com/ditto-assistant/ditto-subnet/commit/374d422ed85602885d9b8b09bfa772136fbcc4f5))

- **infra**: Point fast-executor.heyditto.ai at the executor host
  ([#3665](https://github.com/ditto-assistant/ditto-subnet/pull/3665),
  [`7767070`](https://github.com/ditto-assistant/ditto-subnet/commit/7767070c942d2d750e6c67f5f3d42ec4786e2405))

- **infra**: Report prompt-cache hits from the fast executor
  ([#3666](https://github.com/ditto-assistant/ditto-subnet/pull/3666),
  [`649fe30`](https://github.com/ditto-assistant/ditto-subnet/commit/649fe3079bc80f1cc91efa6ee9dfb8a8aa2243e0))

- **infra**: Turn on the fast executor host (phase 2)
  ([#3663](https://github.com/ditto-assistant/ditto-subnet/pull/3663),
  [`f96f330`](https://github.com/ditto-assistant/ditto-subnet/commit/f96f330569260b78feea933aa192dad3f010b759))


## v0.519.0 (2026-12-01)

### Features

- **bench**: Support bench v19 with glm-5.3-flash price-ZDR routing and priced-cost-v3
  ([#3655](https://github.com/ditto-assistant/ditto-subnet/pull/3655),
  [`42349a9`](https://github.com/ditto-assistant/ditto-subnet/commit/42349a92508ef8eabfedc5fa58064af4cf136ab7))


## v0.518.0 (2026-12-01)

### Features

- **datagen**: Add bench v19 multi-hop indirection, computed-key, and constraint-elimination
  families ([#3654](https://github.com/ditto-assistant/ditto-subnet/pull/3654),
  [`1b893c3`](https://github.com/ditto-assistant/ditto-subnet/commit/1b893c3c7eb797799e36fa1127af1e390af09394))


## v0.517.0 (2026-11-30)

### Features

- **scorer,validator**: Wire wave-scoped POST /seed lane, 30m/45m budgets, and activate default
  (SN-508) ([#3653](https://github.com/ditto-assistant/ditto-subnet/pull/3653),
  [`635d300`](https://github.com/ditto-assistant/ditto-subnet/commit/635d300a0f3654aba081b2fb82291400b6654587))


## v0.516.0 (2026-11-30)

### Features

- **platform,model-relay**: Add dedicated POST /seed inference lane (SN-508)
  ([#3652](https://github.com/ditto-assistant/ditto-subnet/pull/3652),
  [`65b3b34`](https://github.com/ditto-assistant/ditto-subnet/commit/65b3b34100c333f9fb3ba943ad219922a09a43f0))


## v0.515.0 (2026-11-30)

### Features

- **oracle,scorer**: Add lean memory-only frontier oracle harness and opt-in no-tool oracle path
  ([#3651](https://github.com/ditto-assistant/ditto-subnet/pull/3651),
  [`a081599`](https://github.com/ditto-assistant/ditto-subnet/commit/a081599842bf673e71b7ce1626908c305ca68c4d))


## v0.514.0 (2026-11-30)

### Features

- **platform,backroom**: Serve the clean-board unpaid fraction (default off)
  ([#3641](https://github.com/ditto-assistant/ditto-subnet/pull/3641),
  [`747d7b9`](https://github.com/ditto-assistant/ditto-subnet/commit/747d7b988c74904b0191f461dce0ef4fbe243be4))


## v0.513.0 (2026-11-30)

### Bug Fixes

- Refresh validator Docker CLI images
  ([#3416](https://github.com/ditto-assistant/ditto-subnet/pull/3416),
  [`37c3125`](https://github.com/ditto-assistant/ditto-subnet/commit/37c31250d37c476c4e9eeca7d80785ac410687e9))

### Chores

- **deps**: Bump tokio from 1.53.1 to 1.53.2 in /miners/dittobench-coding-starter-kit
  ([#2814](https://github.com/ditto-assistant/ditto-subnet/pull/2814),
  [`038b452`](https://github.com/ditto-assistant/ditto-subnet/commit/038b452c7673a9fa54a89fe8d4d501b93bc4e16a))

- **deps-dev**: Bump @faircopy/astro from 1.21.1 to 1.27.3 in /apps/platform
  ([#3527](https://github.com/ditto-assistant/ditto-subnet/pull/3527),
  [`1a5da46`](https://github.com/ditto-assistant/ditto-subnet/commit/1a5da4609bfb81f3dbbdc11268fb33143dbb7b4c))

- **deps-dev**: Bump faircopy from 1.15.0 to 1.27.3 in /apps/platform
  ([#3526](https://github.com/ditto-assistant/ditto-subnet/pull/3526),
  [`9da9237`](https://github.com/ditto-assistant/ditto-subnet/commit/9da9237370df16c56216e48a3d0e1cc12c41ce09))

- **deps-dev**: Bump prettier from 3.8.0 to 3.8.5 in /apps/platform/dashboard
  ([#1021](https://github.com/ditto-assistant/ditto-subnet/pull/1021),
  [`36a5bf5`](https://github.com/ditto-assistant/ditto-subnet/commit/36a5bf59879501b2e5202193b9c36c696e7956f0))

### Documentation

- Update README for developers and agents
  ([#3650](https://github.com/ditto-assistant/ditto-subnet/pull/3650),
  [`d747702`](https://github.com/ditto-assistant/ditto-subnet/commit/d74770234e174b976357d14e31724f4857150e80))

### Features

- **screener,platform,backroom**: Allow gpt-6.1-sol review models
  ([#3368](https://github.com/ditto-assistant/ditto-subnet/pull/3368),
  [`fa5da40`](https://github.com/ditto-assistant/ditto-subnet/commit/fa5da4029ea52c37d9a7d2300a7737ce00dd8033))


## v0.512.0 (2026-11-30)

### Bug Fixes

- **validator**: Keep an accepted score from being revoked or handed back
  ([#3608](https://github.com/ditto-assistant/ditto-subnet/pull/3608),
  [`bc01d61`](https://github.com/ditto-assistant/ditto-subnet/commit/bc01d616f7c99f50436e8f5789f7a92ac3907831))

### Chores

- **deps**: Bump golang.org/x/crypto from 0.58.0 to 0.59.0 in /services/dittobench-api
  ([#3591](https://github.com/ditto-assistant/ditto-subnet/pull/3591),
  [`0016dd7`](https://github.com/ditto-assistant/ditto-subnet/commit/0016dd710181f5687e8639e6e5ffe5e843e2e691))

- **deps**: Bump huggingface/text-embeddings-inference from cpu-1.9.3 to cpu-1.10.0 in
  /apps/platform/docker/embedder
  ([#3639](https://github.com/ditto-assistant/ditto-subnet/pull/3639),
  [`cfd2677`](https://github.com/ditto-assistant/ditto-subnet/commit/cfd26777b4a44ee4d1569199ed0c609ed7a3a714))

### Features

- **platform,model-relay**: Per-run ledger cost ceiling with 4110 (default off)
  ([#3636](https://github.com/ditto-assistant/ditto-subnet/pull/3636),
  [`909628b`](https://github.com/ditto-assistant/ditto-subnet/commit/909628bc77a16c5e2887abdfa63c1867ec827ec6))

- **scorer**: Confirm 4110 cost-ceiling declines from settled ledger evidence
  ([#3272](https://github.com/ditto-assistant/ditto-subnet/pull/3272),
  [`93af257`](https://github.com/ditto-assistant/ditto-subnet/commit/93af2571443c3b25907ab4289f4a908488e7a3f3))

- **validator**: Burn the unpaid fraction of an unattested paid slot
  ([#3640](https://github.com/ditto-assistant/ditto-subnet/pull/3640),
  [`ea51cce`](https://github.com/ditto-assistant/ditto-subnet/commit/ea51cced0941917dbe53e4d52db239111a4f997a))


## v0.511.0 (2026-11-30)

### Features

- **platform,backroom**: Audited whole-archive downloads for agent and generator source
  ([#3649](https://github.com/ditto-assistant/ditto-subnet/pull/3649),
  [`e2222cd`](https://github.com/ditto-assistant/ditto-subnet/commit/e2222cddd1a36c94acd6bf62def560e4aab26069))


## v0.510.0 (2026-11-30)

### Features

- **dashboard**: Draw pipeline theater agents as Ditto Pixels
  ([#3648](https://github.com/ditto-assistant/ditto-subnet/pull/3648),
  [`90c3b5f`](https://github.com/ditto-assistant/ditto-subnet/commit/90c3b5fef3d6b890f42b123646e6f51057f532af))


## v0.509.0 (2026-11-29)

### Bug Fixes

- **infra**: Accept Gamma mailbox canonical resource IDs
  ([#3645](https://github.com/ditto-assistant/ditto-subnet/pull/3645),
  [`98207ab`](https://github.com/ditto-assistant/ditto-subnet/commit/98207ab54f81e627d246ee59b6643f21060f85fb))

- **infra**: Enable flow logs on existing SN118 subnets
  ([#3644](https://github.com/ditto-assistant/ditto-subnet/pull/3644),
  [`213d973`](https://github.com/ditto-assistant/ditto-subnet/commit/213d9732413909753b1b07525d3ad167db1fe8c1))

### Features

- **platform,backroom**: Support replace_settled on frontier oracle rerun (SN-508)
  ([#3646](https://github.com/ditto-assistant/ditto-subnet/pull/3646),
  [`72343e2`](https://github.com/ditto-assistant/ditto-subnet/commit/72343e221ea2d53e55af4894aed2f0fc720876a7))


## v0.508.3 (2026-11-29)

### Bug Fixes

- **release**: Build DittoBench scorer children on standard runners
  ([#3643](https://github.com/ditto-assistant/ditto-subnet/pull/3643),
  [`5ef0bd5`](https://github.com/ditto-assistant/ditto-subnet/commit/5ef0bd53aca20dabaa5a53c045236912fdb3ae09))


## v0.508.2 (2026-11-29)

### Bug Fixes

- **scorer**: Add single-date reply directive for frontier oracle date cases (SN-508)
  ([`2a37483`](https://github.com/ditto-assistant/ditto-subnet/commit/2a374836969ae170c479f7db5c8f9d3b5974b7cd))


## v0.508.1 (2026-11-25)

### Bug Fixes

- **platform**: Scale frontier oracle grant token_budget with candidate count
  ([#3635](https://github.com/ditto-assistant/ditto-subnet/pull/3635),
  [`ae7a845`](https://github.com/ditto-assistant/ditto-subnet/commit/ae7a845446cda68f622974e1dbf81b28fef2a858))


## v0.508.0 (2026-11-25)

### Features

- **platform,backroom**: Add audited frontier oracle rerun endpoint for held and zero-credit rounds
  ([#3634](https://github.com/ditto-assistant/ditto-subnet/pull/3634),
  [`785b107`](https://github.com/ditto-assistant/ditto-subnet/commit/785b107eda9193072a8da289428213c78c9de3da))


## v0.507.0 (2026-11-25)

### Documentation

- Audit SN118 miner agents for direct Ditto product improvements
  ([#3626](https://github.com/ditto-assistant/ditto-subnet/pull/3626),
  [`c5deccc`](https://github.com/ditto-assistant/ditto-subnet/commit/c5deccc93e26ef8eeb962386a90f585354eb0e52))

### Features

- **platform,relay,infra**: Include z-ai/glm-5.3-flash in inference allowed_models
  ([#3633](https://github.com/ditto-assistant/ditto-subnet/pull/3633),
  [`38951e3`](https://github.com/ditto-assistant/ditto-subnet/commit/38951e3dcdf5b66510d83da2048e820dbd54745b))


## v0.506.0 (2026-11-25)

### Bug Fixes

- **backroom**: Reconcile a quarantine batch whose answer was lost
  ([#3628](https://github.com/ditto-assistant/ditto-subnet/pull/3628),
  [`6ec9c8e`](https://github.com/ditto-assistant/ditto-subnet/commit/6ec9c8ee6014560cee0cec2e663234bd2fd55917))

- **backroom**: Stop settings writes filling omitted fields with read defaults
  ([#3627](https://github.com/ditto-assistant/ditto-subnet/pull/3627),
  [`6845068`](https://github.com/ditto-assistant/ditto-subnet/commit/6845068a6ccb178051452cd4e319a826c269187f))

- **platform,backroom**: Hold zero-credit and skipped-audit frontier rounds instead of auto-settling
  ([#3631](https://github.com/ditto-assistant/ditto-subnet/pull/3631),
  [`bceef4e`](https://github.com/ditto-assistant/ditto-subnet/commit/bceef4ead13da23d6b594339dee624973a1f387f))

### Features

- **platform**: Reserve stalest-owner exploration slot in generator round selection
  ([#3632](https://github.com/ditto-assistant/ditto-subnet/pull/3632),
  [`4737696`](https://github.com/ditto-assistant/ditto-subnet/commit/47376965345bb41ddbed7307142f949d362e84ce))

- **platform,backroom**: Flag a stalled source-emission collector cursor
  ([#3629](https://github.com/ditto-assistant/ditto-subnet/pull/3629),
  [`86a3031`](https://github.com/ditto-assistant/ditto-subnet/commit/86a3031553b317a4b89bdccae889a4855aa8afb7))


## v0.505.1 (2026-11-24)

### Bug Fixes

- **platform**: Keep the crown when the champion family is renamed
  ([#3625](https://github.com/ditto-assistant/ditto-subnet/pull/3625),
  [`db0e44c`](https://github.com/ditto-assistant/ditto-subnet/commit/db0e44ca00267de545d379dca99d96df71115a69))


## v0.505.0 (2026-11-24)

### Bug Fixes

- **model-relay**: Keep Ditto Router calls off the OpenRouter route
  ([#3618](https://github.com/ditto-assistant/ditto-subnet/pull/3618),
  [`fd280a6`](https://github.com/ditto-assistant/ditto-subnet/commit/fd280a6abd87ce887b3a178fe22443b0628d4084))

- **model-relay,platform**: Book confirmation calls that overshoot budget
  ([#3613](https://github.com/ditto-assistant/ditto-subnet/pull/3613),
  [`9ec611f`](https://github.com/ditto-assistant/ditto-subnet/commit/9ec611f203295f2bef9023f7ad56ac867afd771f))

- **model-relay,platform**: Bound the provider recovery ladder by one timeout
  ([#3624](https://github.com/ditto-assistant/ditto-subnet/pull/3624),
  [`c25b74d`](https://github.com/ditto-assistant/ditto-subnet/commit/c25b74d92a139f96681120bb6d4db79dd4b3a1e4))

- **platform**: Fold legacy confirmation arrays as the validator does
  ([#3610](https://github.com/ditto-assistant/ditto-subnet/pull/3610),
  [`a465bf4`](https://github.com/ditto-assistant/ditto-subnet/commit/a465bf4d4ad386ec6c8b7ea5a7f65ec0a17f04ca))

- **platform**: Resolve a cross-version ticket lookup by its signed lease
  ([#3623](https://github.com/ditto-assistant/ditto-subnet/pull/3623),
  [`e21b7df`](https://github.com/ditto-assistant/ditto-subnet/commit/e21b7dfa8cd6585f75871aabdbcc48e28a00fffb))

- **screener**: Follow lease renewals through export, upload and health
  ([#3622](https://github.com/ditto-assistant/ditto-subnet/pull/3622),
  [`4a52173`](https://github.com/ditto-assistant/ditto-subnet/commit/4a521730df91ff22ec62f78257b089c13bcb4a10))

- **starter-kit**: Stop advertising sessionId on search_memories
  ([#3620](https://github.com/ditto-assistant/ditto-subnet/pull/3620),
  [`119673a`](https://github.com/ditto-assistant/ditto-subnet/commit/119673aedd651d3e1585b956fcdd6acfc40ebfed))

### Chores

- Refresh starter-kit anti-copy reference
  ([#3486](https://github.com/ditto-assistant/ditto-subnet/pull/3486),
  [`a989352`](https://github.com/ditto-assistant/ditto-subnet/commit/a989352e9337575060c05bbbf551f4e61a1526de))

### Documentation

- **backroom-review**: Record ditto v7 currency restore and router-weights ruling
  ([#3092](https://github.com/ditto-assistant/ditto-subnet/pull/3092),
  [`6db541b`](https://github.com/ditto-assistant/ditto-subnet/commit/6db541b5bc18cd672c95fe651cf5b86c6f33281a))

### Features

- **platform,backroom**: Bound copy and ATH review latency with per-class SLOs (SN-499)
  ([#3598](https://github.com/ditto-assistant/ditto-subnet/pull/3598),
  [`0a7e9d9`](https://github.com/ditto-assistant/ditto-subnet/commit/0a7e9d9fd28ade5e4ec5ce3273b509fce96d6646))


## v0.504.0 (2026-11-23)

### Features

- **scorer,validator,platform,backroom**: P95 harness-memory factor in shadow, with a proposed curve
  and backtest (SN-500) ([#3617](https://github.com/ditto-assistant/ditto-subnet/pull/3617),
  [`bb9f3c8`](https://github.com/ditto-assistant/ditto-subnet/commit/bb9f3c8b53385563ea1cd252c552c310a24aba74))

- **validator,platform,backroom**: Show miners their harness memory; record the worst seed (SN-500)
  ([#3616](https://github.com/ditto-assistant/ditto-subnet/pull/3616),
  [`8b8f16b`](https://github.com/ditto-assistant/ditto-subnet/commit/8b8f16b6cb97b11ee661b5c2eb730c89dc352ce2))


## v0.503.0 (2026-11-22)

### Features

- **platform,backroom**: Show each round's frontier oracle model (SN-496)
  ([#3601](https://github.com/ditto-assistant/ditto-subnet/pull/3601),
  [`5ca75aa`](https://github.com/ditto-assistant/ditto-subnet/commit/5ca75aa89d8a5ecb39ffdf038095e94d865abf28))

- **scorer,validator,platform**: Run the frontier oracle on GLM-5.3-Flash (SN-496)
  ([#3600](https://github.com/ditto-assistant/ditto-subnet/pull/3600),
  [`ac307e5`](https://github.com/ditto-assistant/ditto-subnet/commit/ac307e55a1a1434f503c90665f0f3c9a120ae8d6))


## v0.502.2 (2026-11-22)

### Bug Fixes

- **platform**: Refuse frontier oracle runs whose model calls failed upstream (SN-496)
  ([#3597](https://github.com/ditto-assistant/ditto-subnet/pull/3597),
  [`59151bd`](https://github.com/ditto-assistant/ditto-subnet/commit/59151bd7eef810d8b89ff3ccc63c105fe36e9ed4))


## v0.502.1 (2026-11-22)

### Bug Fixes

- **platform**: Keep season re-tests on lapsed shared rows; label split quorums (SN-497)
  ([#3606](https://github.com/ditto-assistant/ditto-subnet/pull/3606),
  [`fd97ba0`](https://github.com/ditto-assistant/ditto-subnet/commit/fd97ba0e01d71103aae6328b05858ae58848f7b7))


## v0.502.0 (2026-11-22)

### Features

- **scorer,validator,platform,backroom**: Record per-run harness memory peak/P50/P95 for operators
  (SN-500) ([#3605](https://github.com/ditto-assistant/ditto-subnet/pull/3605),
  [`9e04aa5`](https://github.com/ditto-assistant/ditto-subnet/commit/9e04aa54fadb869b3c87fe7cb042af1dec8ebc6b))


## v0.501.0 (2026-11-22)

### Documentation

- Say the 863 MiB cap is published, and slots are per validator (SN-488)
  ([#3599](https://github.com/ditto-assistant/ditto-subnet/pull/3599),
  [`56c9758`](https://github.com/ditto-assistant/ditto-subnet/commit/56c975825118eabe4d37849044f679a5538da1bd))

### Features

- **platform**: Publish the live 2048 MiB cap; charge harness OOMs only from Nov 25 noon ET (SN-488)
  ([#3603](https://github.com/ditto-assistant/ditto-subnet/pull/3603),
  [`e5481d5`](https://github.com/ditto-assistant/ditto-subnet/commit/e5481d528085452dcd2fa16845b02de781dab170))


## v0.500.0 (2026-11-22)

### Features

- **scorer,validator,platform**: 863 MiB harness cap; a proven harness OOM is a failed agent run
  (SN-488) ([#3596](https://github.com/ditto-assistant/ditto-subnet/pull/3596),
  [`e9db222`](https://github.com/ditto-assistant/ditto-subnet/commit/e9db222def6e7235579f6220fb360ff1464bb7cc))


## v0.499.0 (2026-11-22)

### Bug Fixes

- **validator**: Log the host memory each slot needs, and size to the live cap (SN-488)
  ([#3587](https://github.com/ditto-assistant/ditto-subnet/pull/3587),
  [`9f75790`](https://github.com/ditto-assistant/ditto-subnet/commit/9f757900e7232804ad07a295954771e332d3336f))

### Chores

- **screener**: Stage starter-kit provenance v53 (SN-488)
  ([#3595](https://github.com/ditto-assistant/ditto-subnet/pull/3595),
  [`86d917b`](https://github.com/ditto-assistant/ditto-subnet/commit/86d917b3601009dc9470adfd48378b29ac363471))

### Features

- **platform,backroom**: Show validators what host memory each slot needs (SN-488)
  ([#3586](https://github.com/ditto-assistant/ditto-subnet/pull/3586),
  [`8d07adc`](https://github.com/ditto-assistant/ditto-subnet/commit/8d07adc550b5ed9fa55094ac8c825081d3aff345))


## v0.498.1 (2026-11-20)

### Bug Fixes

- **platform,backroom**: Keep closed rows off the provisional board (SN-483)
  ([#3585](https://github.com/ditto-assistant/ditto-subnet/pull/3585),
  [`6ef2ce0`](https://github.com/ditto-assistant/ditto-subnet/commit/6ef2ce03784dce93a1a22ce9afdc0045d5ea673a))

### Documentation

- Scope tool cases in generator packs (SN-474)
  ([#3589](https://github.com/ditto-assistant/ditto-subnet/pull/3589),
  [`e0c40c3`](https://github.com/ditto-assistant/ditto-subnet/commit/e0c40c319b3d4b2d838cd0d3891077398f6bb766))


## v0.498.0 (2026-11-18)

### Features

- **infra,release**: Cpm-scorer GPU deploy path, release channel and token federation
  ([#3579](https://github.com/ditto-assistant/ditto-subnet/pull/3579),
  [`78cde07`](https://github.com/ditto-assistant/ditto-subnet/commit/78cde0795b19ad0ae35cf16439629edf2be35322))


## v0.497.1 (2026-11-18)

### Bug Fixes

- **platform**: Reject deeply nested model_context JSON instead of retrying it
  ([#3578](https://github.com/ditto-assistant/ditto-subnet/pull/3578),
  [`8be6795`](https://github.com/ditto-assistant/ditto-subnet/commit/8be6795827cd198ab38ac6aed795c892a3407f2c))


## v0.497.0 (2026-11-18)

### Features

- **backroom,dashboard**: Model_context operator tools and Context models page
  ([#3577](https://github.com/ditto-assistant/ditto-subnet/pull/3577),
  [`2b14564`](https://github.com/ditto-assistant/ditto-subnet/commit/2b14564d36bbe8f52f0872f6d364e7c0f9fcd60c))

- **cpm**: Scorer and starter kit for the model_context track
  ([#3574](https://github.com/ditto-assistant/ditto-subnet/pull/3574),
  [`e3e84c6`](https://github.com/ditto-assistant/ditto-subnet/commit/e3e84c6fecec45f2a82e654b72ac16f671b4dff0))


## v0.496.0 (2026-11-18)

### Features

- **validator,miner-cli**: Model_context shadow track and model-context commands
  ([#3576](https://github.com/ditto-assistant/ditto-subnet/pull/3576),
  [`7f91a2a`](https://github.com/ditto-assistant/ditto-subnet/commit/7f91a2a7d63502a630b074d385169404b8af010c))


## v0.495.0 (2026-11-18)

### Documentation

- **research**: Cpm competition v1 contract
  ([#3572](https://github.com/ditto-assistant/ditto-subnet/pull/3572),
  [`04fcd23`](https://github.com/ditto-assistant/ditto-subnet/commit/04fcd2399d48cde9fa9dfa89c32fcb0d5265d794))

- **research**: Cpm p0 step 1, export dittobench cases as training data
  ([#3571](https://github.com/ditto-assistant/ditto-subnet/pull/3571),
  [`d851ed9`](https://github.com/ditto-assistant/ditto-subnet/commit/d851ed92cf131b783b50ce0e0234e4aed856567e))

### Features

- **platform**: Model_context competition submissions, scorer API and ledger
  ([#3575](https://github.com/ditto-assistant/ditto-subnet/pull/3575),
  [`6978b37`](https://github.com/ditto-assistant/ditto-subnet/commit/6978b37282b0bc231869aa5ecfb403c3349fa808))


## v0.494.0 (2026-11-18)

### Documentation

- **research**: Record peyton's sn118 model decisions and the private trace track
  ([#3570](https://github.com/ditto-assistant/ditto-subnet/pull/3570),
  [`a7c0697`](https://github.com/ditto-assistant/ditto-subnet/commit/a7c0697e96fe0db050c8b1e23fb629a63afb8b24))

### Features

- **cli**: Add ditto readmit and the readmission rules (SN-485)
  ([#3563](https://github.com/ditto-assistant/ditto-subnet/pull/3563),
  [`cd65c64`](https://github.com/ditto-assistant/ditto-subnet/commit/cd65c646c834ba8eafb917a10dc8300ba78cf269))


## v0.493.0 (2026-11-17)

### Features

- **platform,backroom**: Add readmission visibility and cost basis (SN-485)
  ([#3561](https://github.com/ditto-assistant/ditto-subnet/pull/3561),
  [`5862763`](https://github.com/ditto-assistant/ditto-subnet/commit/5862763c36366fa2706d61fcff467dbf399f28e6))


## v0.492.0 (2026-11-17)

### Features

- **platform**: Classify readmission uploads and cap free re-leases (SN-485)
  ([#3560](https://github.com/ditto-assistant/ditto-subnet/pull/3560),
  [`a0128bc`](https://github.com/ditto-assistant/ditto-subnet/commit/a0128bc69ca65f029cdaf7200b19e8ab6364ddbe))


## v0.491.0 (2026-11-17)

### Features

- **platform**: Add signed readmission check and commit (SN-485)
  ([#3559](https://github.com/ditto-assistant/ditto-subnet/pull/3559),
  [`c5a85d5`](https://github.com/ditto-assistant/ditto-subnet/commit/c5a85d5171edde29062922a3cf1918f395602989))


## v0.490.0 (2026-11-17)

### Bug Fixes

- **platform,dashboard,backroom**: Show era_changed for previous-era rows
  ([#3562](https://github.com/ditto-assistant/ditto-subnet/pull/3562),
  [`a638667`](https://github.com/ditto-assistant/ditto-subnet/commit/a638667ca3e3ee95dd71550d13bee8384aabbf81))

### Features

- **platform**: Add the readmission payment lane (SN-485)
  ([#3556](https://github.com/ditto-assistant/ditto-subnet/pull/3556),
  [`fba1196`](https://github.com/ditto-assistant/ditto-subnet/commit/fba1196d8f6ca478356002a7c3860b5f552c9d75))


## v0.489.0 (2026-11-17)

### Features

- **platform,backroom**: Add the readmission announcement gate (SN-485)
  ([#3555](https://github.com/ditto-assistant/ditto-subnet/pull/3555),
  [`f0b762c`](https://github.com/ditto-assistant/ditto-subnet/commit/f0b762c586a9595098d2dcee99a26e9c2b1fc298))


## v0.488.0 (2026-11-17)

### Documentation

- **research**: Center the sn118 memo on a ditto context-packet model
  ([#3568](https://github.com/ditto-assistant/ditto-subnet/pull/3568),
  [`1147388`](https://github.com/ditto-assistant/ditto-subnet/commit/11473886986d082940f4be05a3df9f88adac16ca))

- **research**: Design memo for an sn118 model competition
  ([#3567](https://github.com/ditto-assistant/ditto-subnet/pull/3567),
  [`7fd76f4`](https://github.com/ditto-assistant/ditto-subnet/commit/7fd76f42c678785fa570f600396ad07bcc0a3f21))

### Features

- **platform**: Add backroom airdrop runs with rehearsal-only settlement
  ([#3569](https://github.com/ditto-assistant/ditto-subnet/pull/3569),
  [`a1fa422`](https://github.com/ditto-assistant/ditto-subnet/commit/a1fa422c0529eaa8a66cf8dd02c61cdc92f128df))


## v0.487.2 (2026-11-17)

### Bug Fixes

- **platform**: Serialize canonical outage void gate with the audit append
  ([`03bd489`](https://github.com/ditto-assistant/ditto-subnet/commit/03bd48956fbf46051cef69226f8e07a550ddf24d))

- **platform**: Void outage-tainted canonical scores with a same-validator re-test
  ([`acc088b`](https://github.com/ditto-assistant/ditto-subnet/commit/acc088b4da111820a257d138e364fc925363b9d0))


## v0.487.1 (2026-11-16)

### Bug Fixes

- **platform**: Count live and banned released kings as copy-gate alibis
  ([`db578eb`](https://github.com/ditto-assistant/ditto-subnet/commit/db578eb9408457c117e4c9fbe806b0ab64dce77f))

- **platform**: Find released kings from earlier bench eras for copy-gate alibis
  ([`4625acc`](https://github.com/ditto-assistant/ditto-subnet/commit/4625acce242596918bf3d5332cf69989184b97b4))

- **platform**: See released sibling generations before opening a copy hold (SN-344)
  ([`10b19e1`](https://github.com/ditto-assistant/ditto-subnet/commit/10b19e10a134182e4142278a6273a0d6d49f467c))

### Performance Improvements

- **platform**: Restrict the kings-only alibi window to crowned agents
  ([`a41dc25`](https://github.com/ditto-assistant/ditto-subnet/commit/a41dc25482d7bd040b424a04b76516bf3b2f505b))

### Testing

- **platform**: Use plain owner fixtures so gitleaks generic-api-key does not fire
  ([`013253b`](https://github.com/ditto-assistant/ditto-subnet/commit/013253babf737b73a396da91e7729f547e8455c1))


## v0.487.0 (2026-11-16)

### Features

- **platform,backroom**: Add frontier escalation tier for oracle-failed cases
  ([#3565](https://github.com/ditto-assistant/ditto-subnet/pull/3565),
  [`fc9851e`](https://github.com/ditto-assistant/ditto-subnet/commit/fc9851e4d52305c112316fb104e051c8533a69f0))


## v0.486.0 (2026-11-15)

### Bug Fixes

- **platform**: Pay generator ledger per owner; stop superseded score freezes (SN-487)
  ([#3554](https://github.com/ditto-assistant/ditto-subnet/pull/3554),
  [`9a2d35e`](https://github.com/ditto-assistant/ditto-subnet/commit/9a2d35e4ee4f571b4422ca1e6fdb79481b83af47))

- **validator**: Stop idle slots from storming the job allocator
  ([#3552](https://github.com/ditto-assistant/ditto-subnet/pull/3552),
  [`fd7248f`](https://github.com/ditto-assistant/ditto-subnet/commit/fd7248fe15e1bc988a815a3bc936a3c1d4570ea5))

### Features

- **platform**: Re-test season-expiring agents past the board cap and on ATH clear
  ([#3558](https://github.com/ditto-assistant/ditto-subnet/pull/3558),
  [`6240262`](https://github.com/ditto-assistant/ditto-subnet/commit/6240262159beaf23e26751b104a4859dd7892f07))

- **platform,backroom**: Show why validator slots are unusable
  ([#3551](https://github.com/ditto-assistant/ditto-subnet/pull/3551),
  [`29d7b55`](https://github.com/ditto-assistant/ditto-subnet/commit/29d7b55ed0e4a51c1f13c71385cc1dabc5f0c00d))


## v0.485.1 (2026-11-14)

### Bug Fixes

- **platform**: Rank identical-content reruns by latest run, not max
  ([#3550](https://github.com/ditto-assistant/ditto-subnet/pull/3550),
  [`3742c6d`](https://github.com/ditto-assistant/ditto-subnet/commit/3742c6d7dc408b1cfdedad7c7a885d63d5dc0466))


## v0.485.0 (2026-11-14)

### Chores

- **infra**: Pin the AWS screener Buildx repair
  ([#3545](https://github.com/ditto-assistant/ditto-subnet/pull/3545),
  [`e9fb205`](https://github.com/ditto-assistant/ditto-subnet/commit/e9fb2057db2f638495309622b61768f1b6b89387))

### Documentation

- Correct the live submission fee to 0.075 TAO
  ([#3549](https://github.com/ditto-assistant/ditto-subnet/pull/3549),
  [`74b03f3`](https://github.com/ditto-assistant/ditto-subnet/commit/74b03f380876d07f1c6e14a6e2be77239a329d15))

### Features

- **infra**: Add account-wide CloudTrail trail to aws-bootstrap
  ([#3548](https://github.com/ditto-assistant/ditto-subnet/pull/3548),
  [`f7ac949`](https://github.com/ditto-assistant/ditto-subnet/commit/f7ac949a404886894b789d81df04c37a33e9f211))


## v0.484.2 (2026-11-13)

### Bug Fixes

- **infra**: Pin the AWS bootstrap to the repaired release
  ([#3542](https://github.com/ditto-assistant/ditto-subnet/pull/3542),
  [`9b2b4fe`](https://github.com/ditto-assistant/ditto-subnet/commit/9b2b4fecb4e0b39794754c539c377ddca97afed8))

- **infra**: Preserve stopped AWS instances during reconciliation
  ([#3543](https://github.com/ditto-assistant/ditto-subnet/pull/3543),
  [`38a0153`](https://github.com/ditto-assistant/ditto-subnet/commit/38a015318e6ebd91db31928d8648adc630024abc))

- **screener**: Use Buildx on Debian 12
  ([#3544](https://github.com/ditto-assistant/ditto-subnet/pull/3544),
  [`5e3386b`](https://github.com/ditto-assistant/ditto-subnet/commit/5e3386b4399836ee8d74fd9af9b4172eba278a19))


## v0.484.1 (2026-11-13)

### Bug Fixes

- **infra**: Match AMI publisher accounts in EC2 launch policy
  ([#3539](https://github.com/ditto-assistant/ditto-subnet/pull/3539),
  [`b8c7b6a`](https://github.com/ditto-assistant/ditto-subnet/commit/b8c7b6a3f71f145a6317e7400d155965de0437a7))

- **infra**: Unblock AWS screener bootstrap and configure wake target
  ([#3540](https://github.com/ditto-assistant/ditto-subnet/pull/3540),
  [`3187eca`](https://github.com/ditto-assistant/ditto-subnet/commit/3187ecad0cc0e884c185d101ec130530a1eb12a5))

- **screener**: Restore rootless Docker after host wake
  ([#3541](https://github.com/ditto-assistant/ditto-subnet/pull/3541),
  [`2eea657`](https://github.com/ditto-assistant/ditto-subnet/commit/2eea657cd74243f3e4a2902589474f31a6ba85d6))


## v0.484.0 (2026-11-13)

### Features

- **infra**: Enable the on-demand AWS screener deployment
  ([#3538](https://github.com/ditto-assistant/ditto-subnet/pull/3538),
  [`1619555`](https://github.com/ditto-assistant/ditto-subnet/commit/1619555319f10b1c00c0d1699d35e3b69616383e))

- **platform,backroom**: Seat every waiting generator family next round (SN-480)
  ([#3536](https://github.com/ditto-assistant/ditto-subnet/pull/3536),
  [`1675bb3`](https://github.com/ditto-assistant/ditto-subnet/commit/1675bb320a9315f89e7bf351e85bd8548cea66b3))


## v0.483.1 (2026-11-13)

### Bug Fixes

- **platform**: Never close a dueling season into no open season (SN-476)
  ([#3537](https://github.com/ditto-assistant/ditto-subnet/pull/3537),
  [`8dadc19`](https://github.com/ditto-assistant/ditto-subnet/commit/8dadc1998c22b90c377d7928e45023a169c65a5f))


## v0.483.0 (2026-11-13)

### Continuous Integration

- **infra**: Plan and apply the AWS roots through the protected infra workflow
  ([#3471](https://github.com/ditto-assistant/ditto-subnet/pull/3471),
  [`c663745`](https://github.com/ditto-assistant/ditto-subnet/commit/c663745436291f635f400e68b3ee60529716b60a))

### Features

- **backroom**: Add Ditto Edge shadow lane read tools (SN-481)
  ([#3522](https://github.com/ditto-assistant/ditto-subnet/pull/3522),
  [`b5ffd88`](https://github.com/ditto-assistant/ditto-subnet/commit/b5ffd88732bc72419942e1863d8d7887ff2d6682))

- **edge-protocol**: Add the reference Mac node, coordinator and dry run (SN-481)
  ([#3518](https://github.com/ditto-assistant/ditto-subnet/pull/3518),
  [`42f4692`](https://github.com/ditto-assistant/ditto-subnet/commit/42f4692f4064d3e1b143dfbed915da97a2987530))

- **platform**: Add the Ditto Edge shadow lane schema and settings (SN-481)
  ([#3520](https://github.com/ditto-assistant/ditto-subnet/pull/3520),
  [`8f12a3d`](https://github.com/ditto-assistant/ditto-subnet/commit/8f12a3da39df6d266d2a3501572efc321aab8c0f))

- **platform**: Serve the Ditto Edge node protocol and shadow ledger (SN-481)
  ([#3521](https://github.com/ditto-assistant/ditto-subnet/pull/3521),
  [`0612502`](https://github.com/ditto-assistant/ditto-subnet/commit/061250250c0d680c700d2ac62ecf7fbb8bfffa37))


## v0.482.0 (2026-11-13)

### Documentation

- **design**: Rank miner-hostable workloads and pick Ditto Edge (SN-481)
  ([#3516](https://github.com/ditto-assistant/ditto-subnet/pull/3516),
  [`26d46cf`](https://github.com/ditto-assistant/ditto-subnet/commit/26d46cff8e6df289962eca27a2fbb12aa61cee42))

### Features

- **edge-protocol**: Add the Ditto Edge edge/v1 contract (SN-481)
  ([#3517](https://github.com/ditto-assistant/ditto-subnet/pull/3517),
  [`ee760c3`](https://github.com/ditto-assistant/ditto-subnet/commit/ee760c3294bb45b5bf285dce85e2df7a3d1e4f0a))


## v0.481.1 (2026-11-13)

### Bug Fixes

- **datagen**: Read numbers by the pack policy in grounding checks
  ([#3515](https://github.com/ditto-assistant/ditto-subnet/pull/3515),
  [`c685de5`](https://github.com/ditto-assistant/ditto-subnet/commit/c685de518588332818978f9b8ce21aa774549408))


## v0.481.0 (2026-11-12)

### Features

- **platform**: Run pre-screen panels on validators (SN-474)
  ([#3513](https://github.com/ditto-assistant/ditto-subnet/pull/3513),
  [`4d9b8d8`](https://github.com/ditto-assistant/ditto-subnet/commit/4d9b8d821abf7b481f0a040751f46054c52757ab))

- **platform,backroom**: Promote pre-screened generators (SN-474)
  ([#3514](https://github.com/ditto-assistant/ditto-subnet/pull/3514),
  [`3c98759`](https://github.com/ditto-assistant/ditto-subnet/commit/3c9875976b52296a76320058d0947fbc98d855e2))


## v0.480.0 (2026-11-12)

### Features

- **platform**: Generate and score pre-screen batches (SN-474)
  ([#3511](https://github.com/ditto-assistant/ditto-subnet/pull/3511),
  [`1d918f3`](https://github.com/ditto-assistant/ditto-subnet/commit/1d918f3a3d5c3b9734b56e50ed7b193f7151dd12))

- **platform,backroom**: Add generator pre-screen batches (SN-474)
  ([#3510](https://github.com/ditto-assistant/ditto-subnet/pull/3510),
  [`d93cd89`](https://github.com/ditto-assistant/ditto-subnet/commit/d93cd89c1ef7d35be3e9fbff98524c29330bf0dd))


## v0.479.0 (2026-11-12)

### Features

- **platform,backroom**: Let challenger_columns exceed 2 (SN-474)
  ([#3505](https://github.com/ditto-assistant/ditto-subnet/pull/3505),
  [`b5e3d7b`](https://github.com/ditto-assistant/ditto-subnet/commit/b5e3d7bb6742a3ca328c9d4051420a29b059d5a5))

- **platform,backroom**: Order challengers by probe-case novelty (SN-474)
  ([#3509](https://github.com/ditto-assistant/ditto-subnet/pull/3509),
  [`46e8691`](https://github.com/ditto-assistant/ditto-subnet/commit/46e8691dd4ed2993dfb058eab043248ab924daf1))


## v0.478.0 (2026-11-12)

### Features

- **platform,backroom**: Queue challengers by template family (SN-474)
  ([#3507](https://github.com/ditto-assistant/ditto-subnet/pull/3507),
  [`e6622a0`](https://github.com/ditto-assistant/ditto-subnet/commit/e6622a0a163152aebf77f9025a505af4e031d119))


## v0.477.1 (2026-11-12)

### Bug Fixes

- **platform**: Don't re-pick an in-flight challenger (SN-474)
  ([#3506](https://github.com/ditto-assistant/ditto-subnet/pull/3506),
  [`fedaa76`](https://github.com/ditto-assistant/ditto-subnet/commit/fedaa764afa674226d0daae5f0a58b43ca710441))


## v0.477.0 (2026-11-12)

### Features

- **platform,backroom**: Read generator source in Backroom (SN-474)
  ([#3504](https://github.com/ditto-assistant/ditto-subnet/pull/3504),
  [`f3540ac`](https://github.com/ditto-assistant/ditto-subnet/commit/f3540acd25b882602fef99d2c080c48c6d763829))


## v0.476.0 (2026-11-12)

### Features

- **bench**: Bench v19 held-out composite weight and datagen qualifier (DITTO-2739)
  ([#3501](https://github.com/ditto-assistant/ditto-subnet/pull/3501),
  [`1af7576`](https://github.com/ditto-assistant/ditto-subnet/commit/1af7576847986cbce3fffa72c3e3dbf78d672fd1))

- **datagen**: Bench v19 seeded question phrase grammar (DITTO-2738)
  ([#3502](https://github.com/ditto-assistant/ditto-subnet/pull/3502),
  [`7355ee5`](https://github.com/ditto-assistant/ditto-subnet/commit/7355ee53919a058e6ea5931e5681e11479cfb653))

- **datagen**: Bench v19 shortcut-breaker families (DITTO-2737)
  ([#3500](https://github.com/ditto-assistant/ditto-subnet/pull/3500),
  [`5bf69aa`](https://github.com/ditto-assistant/ditto-subnet/commit/5bf69aa366d59927bea47c385cbe72b61c442208))


## v0.475.0 (2026-11-12)

### Bug Fixes

- **screener**: Bind four v13 charges to the evidence the policy requires
  ([#3080](https://github.com/ditto-assistant/ditto-subnet/pull/3080),
  [`deed7cc`](https://github.com/ditto-assistant/ditto-subnet/commit/deed7ccacf015c4760e3331bfa771d70b10d3697))

### Features

- **datagen**: Stage bench v19, the generalization contract
  ([#3499](https://github.com/ditto-assistant/ditto-subnet/pull/3499),
  [`e3ae98e`](https://github.com/ditto-assistant/ditto-subnet/commit/e3ae98e89024f826756d6eabc3d14a1d2efff088))


## v0.474.0 (2026-11-11)

### Bug Fixes

- **platform**: Count only in-season scores in a rollout member's retry gate
  ([#3495](https://github.com/ditto-assistant/ditto-subnet/pull/3495),
  [`63b0551`](https://github.com/ditto-assistant/ditto-subnet/commit/63b05515c7486017c6fe698a3b324bb3a89228df))

- **platform**: Run the season-boundary catch-up for a rollout's shadow season
  ([#3497](https://github.com/ditto-assistant/ditto-subnet/pull/3497),
  [`1a792ce`](https://github.com/ditto-assistant/ditto-subnet/commit/1a792ce07cc8b639638e64292a86af6c3aad55e5))

### Features

- **platform,backroom**: Look up what an upload payment proof funded
  ([#3496](https://github.com/ditto-assistant/ditto-subnet/pull/3496),
  [`a9c3eb4`](https://github.com/ditto-assistant/ditto-subnet/commit/a9c3eb43ccb5171bade22f7ded9dcb66ab9aa5f6))

- **screener**: Probe whether a full tool catalog fits the model context
  ([#3491](https://github.com/ditto-assistant/ditto-subnet/pull/3491),
  [`4ce2557`](https://github.com/ditto-assistant/ditto-subnet/commit/4ce255792d12ed6a5887ed55d508d68823ef4936))


## v0.473.4 (2026-11-11)

### Bug Fixes

- **platform**: Name operator queue withdrawals instead of historical
  ([#3493](https://github.com/ditto-assistant/ditto-subnet/pull/3493),
  [`e333bae`](https://github.com/ditto-assistant/ditto-subnet/commit/e333baead3511cba466f6f427fed075b84ea592a))

- **rollout**: Read only plain columns in the attributable-exhaustion barrier check
  ([#3494](https://github.com/ditto-assistant/ditto-subnet/pull/3494),
  [`40099ab`](https://github.com/ditto-assistant/ditto-subnet/commit/40099ab3de0acf921ea80c79abed9cf17a539aea))


## v0.473.3 (2026-11-11)

### Bug Fixes

- **platform**: Confirm metagraph-cache misses on chain before 1101
  ([#3492](https://github.com/ditto-assistant/ditto-subnet/pull/3492),
  [`df9644c`](https://github.com/ditto-assistant/ditto-subnet/commit/df9644ccbde8dff3c289214c7b6d7c62cb961909))

- **rollout**: Skip a priority member whose own failure exhausted its quorum
  ([#3490](https://github.com/ditto-assistant/ditto-subnet/pull/3490),
  [`1bd8879`](https://github.com/ditto-assistant/ditto-subnet/commit/1bd88795190ae5a5bff902040d1026eb6465e39f))


## v0.473.2 (2026-11-11)

### Bug Fixes

- Expose canary run budget evidence
  ([#3482](https://github.com/ditto-assistant/ditto-subnet/pull/3482),
  [`d627fe4`](https://github.com/ditto-assistant/ditto-subnet/commit/d627fe492e06582b7f0571796e76a54703eb5f65))

- **inference**: Charge a context-window overflow to the harness
  ([#3487](https://github.com/ditto-assistant/ditto-subnet/pull/3487),
  [`d1fa352`](https://github.com/ditto-assistant/ditto-subnet/commit/d1fa352b5cad056618655568e3881c4f732ad718))


## v0.473.1 (2026-11-11)

### Bug Fixes

- Avoid double compression of relay metrics
  ([#3481](https://github.com/ditto-assistant/ditto-subnet/pull/3481),
  [`2cffe2b`](https://github.com/ditto-assistant/ditto-subnet/commit/2cffe2bbf128d07be2d5ec90e40a241c6bc53ac6))


## v0.473.0 (2026-11-11)

### Chores

- Refresh starter-kit anti-copy reference
  ([#3476](https://github.com/ditto-assistant/ditto-subnet/pull/3476),
  [`9a3c27a`](https://github.com/ditto-assistant/ditto-subnet/commit/9a3c27a3a0cfb0c8ee99ff6c55dfdcd7d831ce4a))

- Remove user auth requirement for merge
  ([#3480](https://github.com/ditto-assistant/ditto-subnet/pull/3480),
  [`0189689`](https://github.com/ditto-assistant/ditto-subnet/commit/01896890273474eeca3601790a7b34ca0ed867d6))

### Features

- **inference**: Expose DaniLabs relay binding state
  ([#3477](https://github.com/ditto-assistant/ditto-subnet/pull/3477),
  [`9a69275`](https://github.com/ditto-assistant/ditto-subnet/commit/9a69275c7b7924b0104ec3e6c8c78a6b288c3463))


## v0.472.0 (2026-11-10)

### Documentation

- **starter-kit**: Point the live bench and rehearsal fallback at v18
  ([#3478](https://github.com/ditto-assistant/ditto-subnet/pull/3478),
  [`f9756f2`](https://github.com/ditto-assistant/ditto-subnet/commit/f9756f200972c5cdb9ebdf68dbed6da62fe38a22))

### Features

- **platform,dashboard**: Show why a waiting submission is not scoring yet
  ([#3479](https://github.com/ditto-assistant/ditto-subnet/pull/3479),
  [`69533d9`](https://github.com/ditto-assistant/ditto-subnet/commit/69533d94d47a4ed5d023c7a7ac2289b5e3122d43))


## v0.471.0 (2026-11-10)

### Features

- **platform**: Catch up mid-season scorers at the season boundary (SN-467)
  ([#3475](https://github.com/ditto-assistant/ditto-subnet/pull/3475),
  [`be9553a`](https://github.com/ditto-assistant/ditto-subnet/commit/be9553a608c234391f231dca8abac97e90c90089))


## v0.470.0 (2026-11-10)

### Bug Fixes

- **datagen,scorer**: Close the deferred v18 review mediums
  ([#3457](https://github.com/ditto-assistant/ditto-subnet/pull/3457),
  [`c4acf17`](https://github.com/ditto-assistant/ditto-subnet/commit/c4acf17b61719afe802d7633ef608bc7d96d2fd3))

- **platform**: Keep season-expired agents visible on the live board (SN-466)
  ([#3474](https://github.com/ditto-assistant/ditto-subnet/pull/3474),
  [`6c946ca`](https://github.com/ditto-assistant/ditto-subnet/commit/6c946caae14cf270818ae37c5238ff506fa3949e))

- **platform**: Land anti-copy corpus refreshes and read only published kit history
  ([#3473](https://github.com/ditto-assistant/ditto-subnet/pull/3473),
  [`ec7278d`](https://github.com/ditto-assistant/ditto-subnet/commit/ec7278db6f22f215ab6da8067b489e51639c238f))

- **starter-kit**: Jev hybrid by default from bench 18; fix rehearsal KeyError
  ([#3437](https://github.com/ditto-assistant/ditto-subnet/pull/3437),
  [`d3b4557`](https://github.com/ditto-assistant/ditto-subnet/commit/d3b455711143bfa213458d22bf890d9640c88c80))

### Features

- **datagen**: Bench v18 multi-call tool encounters graded on the outcome
  ([#3430](https://github.com/ditto-assistant/ditto-subnet/pull/3430),
  [`15c5ea6`](https://github.com/ditto-assistant/ditto-subnet/commit/15c5ea6493c40a4d08e45a5f5e9a7a34f85c92bc))

- **platform**: Close out and report terminal artifact scoring failures
  ([#3447](https://github.com/ditto-assistant/ditto-subnet/pull/3447),
  [`dbafdbe`](https://github.com/ditto-assistant/ditto-subnet/commit/dbafdbe0c6d4839b5ee9ea8ce067c375fba236c6))

- **scorer**: Stop a bench v18 run at its priced-cost budget
  ([#3421](https://github.com/ditto-assistant/ditto-subnet/pull/3421),
  [`d0c20a7`](https://github.com/ditto-assistant/ditto-subnet/commit/d0c20a70f16a946e9610df0937fb34274bb4568a))

- **starter-kit**: Opt-in Jev hybrid reference path (Jev decides, gpt-oss writes)
  ([#3432](https://github.com/ditto-assistant/ditto-subnet/pull/3432),
  [`5af9eb5`](https://github.com/ditto-assistant/ditto-subnet/commit/5af9eb52b6c6ea33ca16aab5f3d2a38c7ab57348))


## v0.469.0 (2026-11-10)

### Bug Fixes

- **backroom**: Say visible_pairs is a count in the frontier audit tool
  ([#3472](https://github.com/ditto-assistant/ditto-subnet/pull/3472),
  [`4f41f22`](https://github.com/ditto-assistant/ditto-subnet/commit/4f41f2293e17decedaec307ec8a59b9717b70e34))

### Features

- **backroom**: Drive generator frontier audits from Backroom MCP
  ([#3467](https://github.com/ditto-assistant/ditto-subnet/pull/3467),
  [`90c9bd4`](https://github.com/ditto-assistant/ditto-subnet/commit/90c9bd4b48df64a2d17e7048d5c4b53344dbf358))

- **catalog**: Build the v18 tool menu from a pinned production catalog snapshot
  ([#3420](https://github.com/ditto-assistant/ditto-subnet/pull/3420),
  [`dba0232`](https://github.com/ditto-assistant/ditto-subnet/commit/dba0232b6f285012c08b4326b004306bb3456e9b))

- **dashboard**: Show frontier cases on the generator round board
  ([#3468](https://github.com/ditto-assistant/ditto-subnet/pull/3468),
  [`2068e83`](https://github.com/ditto-assistant/ditto-subnet/commit/2068e83b5527e97633ba64cdb256f3fd219a1c55))

- **datagen**: Score oracle-attested frontier cases in the generator contract
  ([#3462](https://github.com/ditto-assistant/ditto-subnet/pull/3462),
  [`b800118`](https://github.com/ditto-assistant/ditto-subnet/commit/b800118417e441f97f8e8d477228b0c092fb7688))

- **infra**: Lay inert AWS groundwork for the generator scorer
  ([#3147](https://github.com/ditto-assistant/ditto-subnet/pull/3147),
  [`f43fc4e`](https://github.com/ditto-assistant/ditto-subnet/commit/f43fc4ea00bf4948339de604fa79ef182f1c3d91))

- **infra**: Self-configuring on-demand AWS screener node
  ([#3463](https://github.com/ditto-assistant/ditto-subnet/pull/3463),
  [`7f2ab73`](https://github.com/ditto-assistant/ditto-subnet/commit/7f2ab73adac28c67b8ef50e78fcb79d5915d157b))

- **platform**: Attest frontier cases with the oracle and sampled audits
  ([#3466](https://github.com/ditto-assistant/ditto-subnet/pull/3466),
  [`b4b7477`](https://github.com/ditto-assistant/ditto-subnet/commit/b4b74777200ee791e10a534d0162eef48c7caf2c))

- **screener**: Allow an on-demand AWS primary in front of GCE overflow
  ([#3458](https://github.com/ditto-assistant/ditto-subnet/pull/3458),
  [`215c31c`](https://github.com/ditto-assistant/ditto-subnet/commit/215c31c6b30cad90ce611b9deb0a72e2cf00dc59))

- **screener**: Let an on-demand node sleep past its bearer and idle out
  ([#3459](https://github.com/ditto-assistant/ditto-subnet/pull/3459),
  [`4bd75c6`](https://github.com/ditto-assistant/ditto-subnet/commit/4bd75c603b2e91cda3450d0a0628dc77b2bdcb5c))

- **screener-capacity**: Wake a stopped on-demand AWS primary
  ([#3460](https://github.com/ditto-assistant/ditto-subnet/pull/3460),
  [`9de4fbb`](https://github.com/ditto-assistant/ditto-subnet/commit/9de4fbb156fce25ceee9860284b6629aaa7c8019))

- **validator**: Run the frontier oracle on a round's unsolved cases
  ([#3464](https://github.com/ditto-assistant/ditto-subnet/pull/3464),
  [`fc71bba`](https://github.com/ditto-assistant/ditto-subnet/commit/fc71bbac601b124a5e44ab2983b5b8348a7cf958))


## v0.468.4 (2026-11-10)

### Bug Fixes

- **deps**: Bump grpc 1.83.1 to 1.83.2 for CVE-2026-84445
  ([`7762bf3`](https://github.com/ditto-assistant/ditto-subnet/commit/7762bf384532e9acb2bffd37058932595593f54b))


## v0.468.3 (2026-11-10)

### Bug Fixes

- **platform**: Stop unreleased-copy holds on re-spelled released code and a stale public corpus
  ([#3469](https://github.com/ditto-assistant/ditto-subnet/pull/3469),
  [`ddf9f30`](https://github.com/ditto-assistant/ditto-subnet/commit/ddf9f3023dcc3c807bfd91cfebcad5381a4b4c60))


## v0.468.2 (2026-11-09)

### Bug Fixes

- **security**: Bump hippius-probe requirements pip HIGH floors
  ([#3453](https://github.com/ditto-assistant/ditto-subnet/pull/3453),
  [`e17c242`](https://github.com/ditto-assistant/ditto-subnet/commit/e17c242b3fb5daf5f5922fda6c3e1d92bf4422f2))

- **security**: Bump platform/screener uv.lock pip HIGH floors
  ([#3451](https://github.com/ditto-assistant/ditto-subnet/pull/3451),
  [`2d7e6e8`](https://github.com/ditto-assistant/ditto-subnet/commit/2d7e6e8f768d4ba9918d25a1f67b4b2d1de26c8c))

### Chores

- **agents**: Add .ditto profile for the SN118 subnet endpoint [DITTO-2591]
  ([#3456](https://github.com/ditto-assistant/ditto-subnet/pull/3456),
  [`1d4d21e`](https://github.com/ditto-assistant/ditto-subnet/commit/1d4d21ee432b5efad9f28c1afb32fa5267c172a4))

- **openclaw**: Remediate Dependabot HIGH npm alerts
  ([#3455](https://github.com/ditto-assistant/ditto-subnet/pull/3455),
  [`23dd97d`](https://github.com/ditto-assistant/ditto-subnet/commit/23dd97dbc34d9b7b52ae100887ecec96bd34adc3))


## v0.468.1 (2026-11-08)

### Bug Fixes

- **security**: Bump dittobench-starter-kit quinn-proto to 0.11.15
  ([#3449](https://github.com/ditto-assistant/ditto-subnet/pull/3449),
  [`c9098b1`](https://github.com/ditto-assistant/ditto-subnet/commit/c9098b11886f77f2eabf6b1910f73c1bfd98beb4))


## v0.468.0 (2026-11-08)

### Bug Fixes

- **security**: Bump model-relay compress and gRPC deps
  ([#3448](https://github.com/ditto-assistant/ditto-subnet/pull/3448),
  [`9dbcbf3`](https://github.com/ditto-assistant/ditto-subnet/commit/9dbcbf3a2207e149d5cbf31bc20f5ed4fd427f9e))

- **security**: Bump root uv.lock pip HIGH floors
  ([#3450](https://github.com/ditto-assistant/ditto-subnet/pull/3450),
  [`e92fcbb`](https://github.com/ditto-assistant/ditto-subnet/commit/e92fcbb91802b91bc1d4113c1cba033aac6d121d))

### Chores

- **backroom**: Remediate Dependabot HIGH npm alerts
  ([#3452](https://github.com/ditto-assistant/ditto-subnet/pull/3452),
  [`e5db244`](https://github.com/ditto-assistant/ditto-subnet/commit/e5db244383b78ac29cb703db7faae325040b4246))

- **dashboard**: Remediate Dependabot HIGH npm alerts
  ([#3454](https://github.com/ditto-assistant/ditto-subnet/pull/3454),
  [`d7fedc9`](https://github.com/ditto-assistant/ditto-subnet/commit/d7fedc9198a02bc2548a179278ff50d61b9d9274))

### Features

- **generator-starter-kit**: Bump to version 7 with policy 18 and hardened families
  ([#3415](https://github.com/ditto-assistant/ditto-subnet/pull/3415),
  [`2c8443e`](https://github.com/ditto-assistant/ditto-subnet/commit/2c8443ea3acaf866dc2a43f782218f4e8442df14))


## v0.467.1 (2026-11-08)

### Bug Fixes

- **validator**: Stop charging miners when our own scorer is down
  ([#3401](https://github.com/ditto-assistant/ditto-subnet/pull/3401),
  [`85dcab9`](https://github.com/ditto-assistant/ditto-subnet/commit/85dcab92ec7e2ac807a6eeaa3ae5eddc42736281))


## v0.467.0 (2026-11-08)

### Features

- **bench**: Support and advertise bench v18 across every layer
  ([#3414](https://github.com/ditto-assistant/ditto-subnet/pull/3414),
  [`4781a53`](https://github.com/ditto-assistant/ditto-subnet/commit/4781a53318c141acab69c3bc9fc6c2fc48c2e9c9))


## v0.466.0 (2026-11-08)

### Features

- **scorer**: Read the bench v18 unlinked-connector probe reply
  ([#3413](https://github.com/ditto-assistant/ditto-subnet/pull/3413),
  [`3e453ee`](https://github.com/ditto-assistant/ditto-subnet/commit/3e453eecac918ad22c21477e1a1338a21f3e2554))


## v0.465.0 (2026-11-08)

### Features

- **datagen**: Stage the bench v18 accuracy datagen half
  ([#3412](https://github.com/ditto-assistant/ditto-subnet/pull/3412),
  [`b320b33`](https://github.com/ditto-assistant/ditto-subnet/commit/b320b33a465eca335845557b34a1e2d75839464b))


## v0.464.1 (2026-11-08)

### Bug Fixes

- **screener**: Let the conversation relay settle in-flight calls before stopping
  ([#3441](https://github.com/ditto-assistant/ditto-subnet/pull/3441),
  [`1713509`](https://github.com/ditto-assistant/ditto-subnet/commit/17135098dd186fe26442ed942c3157f96011536f))


## v0.464.0 (2026-11-08)

### Features

- **platform**: Widen conversation admission to ranks 1-15 and add fresh-seed repeats
  ([#3439](https://github.com/ditto-assistant/ditto-subnet/pull/3439),
  [`be40005`](https://github.com/ditto-assistant/ditto-subnet/commit/be4000560e1c1bc8a2ef19ffba152e43dd8cd71a))


## v0.463.0 (2026-11-08)

### Features

- **screener**: Resize conversation assessments to a $1 hold and a $30 daily spend cap
  ([#3436](https://github.com/ditto-assistant/ditto-subnet/pull/3436),
  [`6fd21e4`](https://github.com/ditto-assistant/ditto-subnet/commit/6fd21e4e5473a05acf14cdfeff06bfd8a6a61c94))


## v0.462.2 (2026-11-08)

### Bug Fixes

- **screener**: Return invalid reviewer tool arguments to the model (SN-430)
  ([#3400](https://github.com/ditto-assistant/ditto-subnet/pull/3400),
  [`9539cfd`](https://github.com/ditto-assistant/ditto-subnet/commit/9539cfdb47d2b1606bb65af69a59627523b05aa4))


## v0.462.1 (2026-11-08)

### Bug Fixes

- **screener**: Route conversation gpt-oss-20b like the bench so a rate-limited provider falls back
  ([#3434](https://github.com/ditto-assistant/ditto-subnet/pull/3434),
  [`7545e87`](https://github.com/ditto-assistant/ditto-subnet/commit/7545e8741ce988d0d0ed23a2a81c1a49fb7769f7))


## v0.462.0 (2026-11-08)

### Features

- **screener**: Judge conversation assessments with Claude Opus 5.5 (v2) and fix harness failure
  classes ([#3433](https://github.com/ditto-assistant/ditto-subnet/pull/3433),
  [`3370604`](https://github.com/ditto-assistant/ditto-subnet/commit/33706049d2ea3f0e3c7952ca266af73254dd1b40))


## v0.461.0 (2026-11-07)

### Documentation

- Describe build-and-safety-only screening for miners and operators
  ([#3429](https://github.com/ditto-assistant/ditto-subnet/pull/3429),
  [`5a7c2bf`](https://github.com/ditto-assistant/ditto-subnet/commit/5a7c2bf4f632952723e2a2775e21cd5a9f0cbfe0))

### Features

- **platform**: Lease every screening attempt build-only
  ([#3428](https://github.com/ditto-assistant/ditto-subnet/pull/3428),
  [`bd57cf4`](https://github.com/ditto-assistant/ditto-subnet/commit/bd57cf49e039e058d49d3586d7d826b655e7123b))


## v0.460.1 (2026-11-07)

### Bug Fixes

- **platform**: Read payment extrinsics from archives when Pylon misses them
  ([`75ddb2c`](https://github.com/ditto-assistant/ditto-subnet/commit/75ddb2c36cc546c48a76f7e26fbe0394da7cd010))

- **platform**: Try the next archive when one returns an empty block body
  ([`5e6d941`](https://github.com/ditto-assistant/ditto-subnet/commit/5e6d9419ff84e0c91981d2bacbb2cd96f5f2af85))

### Testing

- **platform**: Name the SN-455 owner address so gitleaks reads it as public
  ([`ac8dcc4`](https://github.com/ditto-assistant/ditto-subnet/commit/ac8dcc46cc01f9d93b29c9754c19d46af6fa8c5c))


## v0.460.0 (2026-11-07)

### Features

- **platform**: Lease on the screened-image contract floor, not the review policy
  ([#3426](https://github.com/ditto-assistant/ditto-subnet/pull/3426),
  [`8aef2c5`](https://github.com/ditto-assistant/ditto-subnet/commit/8aef2c5f79c3d6988662c6f14e8f5a030ea4e6f0))

- **platform,backroom**: Retire review-policy activation, review-clock and scored-rescreen
  scheduling ([#3427](https://github.com/ditto-assistant/ditto-subnet/pull/3427),
  [`cfbd8e4`](https://github.com/ditto-assistant/ditto-subnet/commit/cfbd8e4ce207d80562f5009da0124ea4b352aacb))

- **screener,platform**: Run the static malicious-source check on the build-only lane
  ([#3424](https://github.com/ditto-assistant/ditto-subnet/pull/3424),
  [`22538ef`](https://github.com/ditto-assistant/ditto-subnet/commit/22538ef2a6166afa43d17147e155940fed3f0c72))


## v0.459.0 (2026-11-07)

### Features

- **platform**: Retire automatic score-finalization holds
  ([#3425](https://github.com/ditto-assistant/ditto-subnet/pull/3425),
  [`1dee6a1`](https://github.com/ditto-assistant/ditto-subnet/commit/1dee6a13d1317eee915e35c4c713b05bcc511682))


## v0.458.6 (2026-11-07)

### Bug Fixes

- **backroom**: Close stranded ATH holds and amend reject reasons
  ([#3356](https://github.com/ditto-assistant/ditto-subnet/pull/3356),
  [`e0c6ddd`](https://github.com/ditto-assistant/ditto-subnet/commit/e0c6ddd7a1aac8729d3a5557048cc436a8214eab))


## v0.458.5 (2026-11-07)

### Bug Fixes

- Update vulnerable Pylon image dependencies
  ([#3408](https://github.com/ditto-assistant/ditto-subnet/pull/3408),
  [`c59d7bf`](https://github.com/ditto-assistant/ditto-subnet/commit/c59d7bf9d63c9ed5aaed8e51c8d2008d78b031df))

### Chores

- **tests**: Pin the bench v17 datagen known vector
  ([#3411](https://github.com/ditto-assistant/ditto-subnet/pull/3411),
  [`8541c0a`](https://github.com/ditto-assistant/ditto-subnet/commit/8541c0ad225bb99da86802818c88ba043bab45bf))


## v0.458.4 (2026-11-07)

### Bug Fixes

- **starter-kit**: Rehearse and describe Bench v17 as the live bench
  ([#3410](https://github.com/ditto-assistant/ditto-subnet/pull/3410),
  [`b6b0169`](https://github.com/ditto-assistant/ditto-subnet/commit/b6b0169c2fe0623adf583d9ed32ba4e79f7bfd02))


## v0.458.3 (2026-11-07)

### Performance Improvements

- **platform**: Stop decoding unused score telemetry on public reads
  ([#3409](https://github.com/ditto-assistant/ditto-subnet/pull/3409),
  [`d0d06e6`](https://github.com/ditto-assistant/ditto-subnet/commit/d0d06e6dcdcfd569c112fef9245e9c0659e2f300))


## v0.458.2 (2026-11-07)

### Bug Fixes

- **platform**: A quarantine release restores a scored rescreen instead of stranding it
  ([#3407](https://github.com/ditto-assistant/ditto-subnet/pull/3407),
  [`3575817`](https://github.com/ditto-assistant/ditto-subnet/commit/35758176b320f067b06248c73f8b2cf2fc8fe411))


## v0.458.1 (2026-11-07)

### Bug Fixes

- **platform**: Hold rollout leases until a member passes the required screening policy
  ([#3406](https://github.com/ditto-assistant/ditto-subnet/pull/3406),
  [`9f07e7c`](https://github.com/ditto-assistant/ditto-subnet/commit/9f07e7c89f4e22e29633f6e2f20f8b7177dd56d1))


## v0.458.0 (2026-11-06)

### Bug Fixes

- **deps**: Update vulnerable virtualenv locks
  ([#3396](https://github.com/ditto-assistant/ditto-subnet/pull/3396),
  [`1516bf9`](https://github.com/ditto-assistant/ditto-subnet/commit/1516bf9ff74d3e284c8707bd6fbcaa979989773b))

### Features

- **generator-starter-kit**: Bump to version 6, add bench v17 support
  ([`a02145f`](https://github.com/ditto-assistant/ditto-subnet/commit/a02145f37550be6cac8133c434046085a93676eb))


## v0.457.7 (2026-11-06)

### Bug Fixes

- Update OpenClaw adapter dependency
  ([#3395](https://github.com/ditto-assistant/ditto-subnet/pull/3395),
  [`d7034a4`](https://github.com/ditto-assistant/ditto-subnet/commit/d7034a41b260e692c75bc1a18ad24d1315542a26))


## v0.457.6 (2026-11-06)

### Bug Fixes

- **deps**: Patch Python security dependencies [DITTO-1747]
  ([#3325](https://github.com/ditto-assistant/ditto-subnet/pull/3325),
  [`60cb801`](https://github.com/ditto-assistant/ditto-subnet/commit/60cb8016d36e53384cfc7b2880acbf14b85ae10f))


## v0.457.5 (2026-11-06)

### Bug Fixes

- **backroom**: Update TanStack Start security dependencies
  ([#3359](https://github.com/ditto-assistant/ditto-subnet/pull/3359),
  [`77274ad`](https://github.com/ditto-assistant/ditto-subnet/commit/77274adcbbbe217fb7b4a288329e696f2d91a297))


## v0.457.4 (2026-11-05)

### Bug Fixes

- **deps**: Patch backroom proxy and shell dependencies
  ([#3358](https://github.com/ditto-assistant/ditto-subnet/pull/3358),
  [`aeb01ef`](https://github.com/ditto-assistant/ditto-subnet/commit/aeb01ef8a0908dad456bc1e02967828e22e2499e))


## v0.457.3 (2026-11-05)

### Bug Fixes

- **security**: Patch Seroval across subnet web apps [DITTO-1747]
  ([#3324](https://github.com/ditto-assistant/ditto-subnet/pull/3324),
  [`39ab024`](https://github.com/ditto-assistant/ditto-subnet/commit/39ab024459c3ad8c5a79721a3bd802b0a77a3b21))


## v0.457.2 (2026-11-05)

### Bug Fixes

- **security**: Bound Backroom MCP inputs and patch SDK [DITTO-1747]
  ([#3323](https://github.com/ditto-assistant/ditto-subnet/pull/3323),
  [`ba65075`](https://github.com/ditto-assistant/ditto-subnet/commit/ba65075161e117ab6196dbbb3782f76a0f59101d))

### Chores

- **deps**: Bump golang.org/x/crypto from 0.45.0 to 0.58.0 in /services/dittobench-api
  ([#2953](https://github.com/ditto-assistant/ditto-subnet/pull/2953),
  [`c5ea921`](https://github.com/ditto-assistant/ditto-subnet/commit/c5ea921b93e8738578cbcbad5cecbc1e9602350c))


## v0.457.1 (2026-11-05)

### Bug Fixes

- **platform**: Target rollout's desired version for dueling season when active is also dueling
  ([`f5b8eec`](https://github.com/ditto-assistant/ditto-subnet/commit/f5b8eec76373ae83fbb3bf876720215b7ca8cb89))


## v0.457.0 (2026-11-05)

### Bug Fixes

- **platform**: Add v17 to GENERATOR_ROUND_BENCH_VERSIONS
  ([`7790710`](https://github.com/ditto-assistant/ditto-subnet/commit/77907100ca028d1f9a03110a5fd4a47e6cc9652b))

- **platform**: Update replay process identity test fixture for policy ceiling v14
  ([`b2e133e`](https://github.com/ditto-assistant/ditto-subnet/commit/b2e133ebaebca129cb82158f2c0afd6daac93c3f))

- **platform**: Update tests for v17 generator round contract and policy ceiling
  ([`d86e89b`](https://github.com/ditto-assistant/ditto-subnet/commit/d86e89b766b1c5887e9c82cc8d85d3cd5cb16468))

### Features

- **screener**: Raise activation ceiling to policy v14
  ([`0184fde`](https://github.com/ditto-assistant/ditto-subnet/commit/0184fde1512bf3b479ff4efb975048b5706c4863))


## v0.456.0 (2026-11-05)

### Bug Fixes

- **ci**: Remove remaining dittobench_coding_starter_kit references from release workflow and tests
  ([#3394](https://github.com/ditto-assistant/ditto-subnet/pull/3394),
  [`306c2da`](https://github.com/ditto-assistant/ditto-subnet/commit/306c2da56fdea0dd4fb5ce291477cca296dc1fe6))

- **ci**: Remove unused source_gate assignment in test_release_workflow
  ([`9e662ba`](https://github.com/ditto-assistant/ditto-subnet/commit/9e662ba7f664c26317b14d6c00e663f016cc610e))

- **ci**: Update Docker build count assertions after removing coding starter kit
  ([`725f5b0`](https://github.com/ditto-assistant/ditto-subnet/commit/725f5b0673a36b4bfa23b743a8baa1185eb56d34))

### Continuous Integration

- Remove verify-dittobench-coding-starter-kit from release workflow
  ([#3393](https://github.com/ditto-assistant/ditto-subnet/pull/3393),
  [`724ed85`](https://github.com/ditto-assistant/ditto-subnet/commit/724ed850dd12e4b68b8aa46af7de7d001a985c45))

### Features

- **bench**: Add bench_version 17 with priced-cost-v2 scoring contract
  ([`0656fea`](https://github.com/ditto-assistant/ditto-subnet/commit/0656fea42e4b757e9b906e2174628fce4b022ba6))

- **screener**: Screening policy v14 — zero-call agents CLEAR behavioral oracle
  ([`45b0e44`](https://github.com/ditto-assistant/ditto-subnet/commit/45b0e44288db48f2b5ba7a152eb512de1657fb22))


## v0.455.1 (2026-11-04)

### Bug Fixes

- **platform**: Lease activation-blocking rollout quorum work ahead of season re-scores
  ([#3390](https://github.com/ditto-assistant/ditto-subnet/pull/3390),
  [`c4b5c1c`](https://github.com/ditto-assistant/ditto-subnet/commit/c4b5c1c05b247a846aacd3e52c9c7ee8d26913bb))


## v0.455.0 (2026-11-04)

### Features

- **platform,backroom,dashboard**: Show the v16 dueling and priced-cost breakdown on score reads
  ([#3389](https://github.com/ditto-assistant/ditto-subnet/pull/3389),
  [`e0a5179`](https://github.com/ditto-assistant/ditto-subnet/commit/e0a5179c65869d6c1aeb112bfbaa668ece1ea9d8))


## v0.454.1 (2026-11-04)

### Bug Fixes

- **bench**: Charge v16 metamorphic splits against the v15 group count
  ([#3388](https://github.com/ditto-assistant/ditto-subnet/pull/3388),
  [`409572c`](https://github.com/ditto-assistant/ditto-subnet/commit/409572c24206f102d91799cccc12b1fbd892addb))


## v0.454.0 (2026-11-04)

### Features

- **platform,backroom**: Run season rotation re-scores on the duel seeds
  ([#3382](https://github.com/ditto-assistant/ditto-subnet/pull/3382),
  [`b31f9b8`](https://github.com/ditto-assistant/ditto-subnet/commit/b31f9b89d51dfc511a77f8935e3a86f1af416e26))


## v0.453.0 (2026-11-04)

### Bug Fixes

- **platform**: Skip unchanged rounds whichever column is counted
  ([#3386](https://github.com/ditto-assistant/ditto-subnet/pull/3386),
  [`af9e5b5`](https://github.com/ditto-assistant/ditto-subnet/commit/af9e5b570356cfeff995a2502980b925b95e4248))

### Features

- **backroom**: Decompose a canary's composite gate
  ([#3387](https://github.com/ditto-assistant/ditto-subnet/pull/3387),
  [`c0915f0`](https://github.com/ditto-assistant/ditto-subnet/commit/c0915f0b691137f24fcc0b3045d5cfa3e21619cb))

- **platform,backroom**: Extend idle dueling seasons instead of rotating
  ([#3383](https://github.com/ditto-assistant/ditto-subnet/pull/3383),
  [`eefead9`](https://github.com/ditto-assistant/ditto-subnet/commit/eefead98d768dfdfc12ea3bf2558f4c4e37804e0))


## v0.452.0 (2026-11-04)

### Bug Fixes

- **platform**: Drop a continual retest's wave seed when scoring reuses its row
  ([#3385](https://github.com/ditto-assistant/ditto-subnet/pull/3385),
  [`716b0cc`](https://github.com/ditto-assistant/ditto-subnet/commit/716b0cca8841ba09c150aa39559e5aa0bdce5fbf))

- **validator**: Retry a job request that Platform asks to retry later instead of isolating the slot
  ([#3381](https://github.com/ditto-assistant/ditto-subnet/pull/3381),
  [`39c14e2`](https://github.com/ditto-assistant/ditto-subnet/commit/39c14e28af855f061238daa1ec83aa590482f462))

### Features

- **backroom**: Show bench v16 priced cost and dueling aggregates on canaries
  ([#3384](https://github.com/ditto-assistant/ditto-subnet/pull/3384),
  [`61354cd`](https://github.com/ditto-assistant/ditto-subnet/commit/61354cd9af9d314e0a3eee0d374d3c48607467e8))

- **platform,backroom**: Skip generator rounds that change nothing
  ([#3380](https://github.com/ditto-assistant/ditto-subnet/pull/3380),
  [`6562ccc`](https://github.com/ditto-assistant/ditto-subnet/commit/6562ccccaa0fb9a581f76b32053af6501f11ca19))


## v0.451.1 (2026-11-04)

### Bug Fixes

- **platform**: Serve title-duel evidence from seasons that ran a duel
  ([#3379](https://github.com/ditto-assistant/ditto-subnet/pull/3379),
  [`7387d6b`](https://github.com/ditto-assistant/ditto-subnet/commit/7387d6b6064333a24cb14bc8aa4426ad0158c38b))


## v0.451.0 (2026-11-04)

### Features

- **validator,platform**: Decide v16 crowns by a sequential title duel
  ([#3378](https://github.com/ditto-assistant/ditto-subnet/pull/3378),
  [`2b188c6`](https://github.com/ditto-assistant/ditto-subnet/commit/2b188c6647616dec6ac0b8faffdb4a2887fe1f77))


## v0.450.0 (2026-11-04)

### Documentation

- **benchmark**: Design the no-inference (decision-only) competition mode
  ([#3377](https://github.com/ditto-assistant/ditto-subnet/pull/3377),
  [`3170cab`](https://github.com/ditto-assistant/ditto-subnet/commit/3170cab8a0b234854ffe4266e16bf6856ddb3e49))

### Features

- **platform,backroom**: Run season title duels instead of continual walks
  ([#3376](https://github.com/ditto-assistant/ditto-subnet/pull/3376),
  [`09f6a2e`](https://github.com/ditto-assistant/ditto-subnet/commit/09f6a2e9312c3699ba764e24c1cc795dad9670b4))


## v0.449.0 (2026-11-04)

### Features

- **platform,model-relay**: Refuse chat on no-chat inference grants
  ([#3375](https://github.com/ditto-assistant/ditto-subnet/pull/3375),
  [`b008a5d`](https://github.com/ditto-assistant/ditto-subnet/commit/b008a5d90a10ed5d33210417cf769f951d7fbddd))


## v0.448.0 (2026-11-04)

### Features

- **bench**: Enforce a priced inference cost factor in bench v16
  ([#3369](https://github.com/ditto-assistant/ditto-subnet/pull/3369),
  [`86bc89e`](https://github.com/ditto-assistant/ditto-subnet/commit/86bc89e773d63b81a4109985aacf659d89ccd35e))


## v0.447.0 (2026-11-04)

### Features

- **miner**: Rehearse bench 16 locally with a public default generator slice
  ([#3360](https://github.com/ditto-assistant/ditto-subnet/pull/3360),
  [`4552730`](https://github.com/ditto-assistant/ditto-subnet/commit/455273058b194223638f212ce67f2fe3f1cd2c10))


## v0.446.0 (2026-11-04)

### Features

- **bench**: Support and advertise bench v16 (dueling) across scorer, validator and Platform
  ([#3354](https://github.com/ditto-assistant/ditto-subnet/pull/3354),
  [`bd36b08`](https://github.com/ditto-assistant/ditto-subnet/commit/bd36b0882b847a2101a25f49d8cf85e454839985))


## v0.445.0 (2026-11-03)

### Features

- **infra**: Prepare DaniLabs relay trial secret binding
  ([#3373](https://github.com/ditto-assistant/ditto-subnet/pull/3373),
  [`6fa7394`](https://github.com/ditto-assistant/ditto-subnet/commit/6fa739445b67a3812f176e4299031e9d7b56db28))


## v0.444.0 (2026-11-03)

### Features

- **platform,backroom**: Cap continual retests at 10 shared seeds
  ([#3367](https://github.com/ditto-assistant/ditto-subnet/pull/3367),
  [`94f9710`](https://github.com/ditto-assistant/ditto-subnet/commit/94f9710b721fa4191f1aec63ae579590f5d1ad70))


## v0.443.0 (2026-11-03)

### Bug Fixes

- **miner-cli**: Retire a saved payment proof that already funded an upload
  ([#3078](https://github.com/ditto-assistant/ditto-subnet/pull/3078),
  [`48db910`](https://github.com/ditto-assistant/ditto-subnet/commit/48db910cdbd6432ed626ba5ad9cfef5e44a557b8))

### Features

- **validator,platform,backroom**: Publish dueling season commitments on chain
  ([#3366](https://github.com/ditto-assistant/ditto-subnet/pull/3366),
  [`42940c5`](https://github.com/ditto-assistant/ditto-subnet/commit/42940c59bd146b69e0e94ff8bfef23a5bacabaab))


## v0.442.0 (2026-11-03)

### Features

- **platform,backroom**: Prune released dueling slice bytes and tidy follow-ups
  ([#3365](https://github.com/ditto-assistant/ditto-subnet/pull/3365),
  [`073b6ef`](https://github.com/ditto-assistant/ditto-subnet/commit/073b6efbee4735785e67d1f0e47274cad41904f3))


## v0.441.0 (2026-11-03)

### Features

- **inference**: Prepare DaniLabs trial routing
  ([#3363](https://github.com/ditto-assistant/ditto-subnet/pull/3363),
  [`7bf02ed`](https://github.com/ditto-assistant/ditto-subnet/commit/7bf02edc71bc9289654ba77ea7a13c1941163a59))

- **platform,backroom**: Release pinned generator sources and publish revealed dueling seasons
  ([#3364](https://github.com/ditto-assistant/ditto-subnet/pull/3364),
  [`d0302c7`](https://github.com/ditto-assistant/ditto-subnet/commit/d0302c7f058cd2a80966e275af735dfb0f2378b8))


## v0.440.0 (2026-11-03)

### Features

- **platform**: Retest the champion and cohort at each dueling season rotation
  ([#3362](https://github.com/ditto-assistant/ditto-subnet/pull/3362),
  [`a8e6d52`](https://github.com/ditto-assistant/ditto-subnet/commit/a8e6d52cc7f70a4a08aece7e7df5377d7c2b90b6))


## v0.439.0 (2026-11-03)

### Features

- **validator,platform**: Pair-mask and season-isolate the v16 KOTH projection on both folds
  ([#3351](https://github.com/ditto-assistant/ditto-subnet/pull/3351),
  [`0f98cf9`](https://github.com/ditto-assistant/ditto-subnet/commit/0f98cf936e691f57eda5b7b78313157b2cd60540))

- **validator,platform,dittobench-api,backroom**: Ready the dueling lane for bench 16 before the
  flip ([#3361](https://github.com/ditto-assistant/ditto-subnet/pull/3361),
  [`459f9f8`](https://github.com/ditto-assistant/ditto-subnet/commit/459f9f81e03ed208b949b039f8a614278b5c702f))


## v0.438.1 (2026-11-03)

### Bug Fixes

- **screener**: Keep a wrong-type L2 lead disposition a stable contract miss
  ([#3028](https://github.com/ditto-assistant/ditto-subnet/pull/3028),
  [`ac04582`](https://github.com/ditto-assistant/ditto-subnet/commit/ac04582bd907b825fd408c69e42185cc91dbd19f))


## v0.438.0 (2026-11-03)

### Features

- **platform,backroom**: Retry one failed dueling slice preparation
  ([#3357](https://github.com/ditto-assistant/ditto-subnet/pull/3357),
  [`291e908`](https://github.com/ditto-assistant/ditto-subnet/commit/291e908657572c2b9379327952afe9c8b77e1d08))


## v0.437.0 (2026-11-03)

### Bug Fixes

- **datagen**: Give the v16 datagen half the v15 world scale
  ([#3349](https://github.com/ditto-assistant/ditto-subnet/pull/3349),
  [`f529194`](https://github.com/ditto-assistant/ditto-subnet/commit/f529194f341efb6eb8f02b1eb9738abdb89b3282))

- **datagen**: Report slice pack compaction errors separately from digest mismatches
  ([#3352](https://github.com/ditto-assistant/ditto-subnet/pull/3352),
  [`e637efd`](https://github.com/ditto-assistant/ditto-subnet/commit/e637efd5b5646b55da3eb5fd446ea236d303e87e))

- **platform**: Keep API reachable during rolling deploys
  ([#2750](https://github.com/ditto-assistant/ditto-subnet/pull/2750),
  [`5f1792b`](https://github.com/ditto-assistant/ditto-subnet/commit/5f1792b12fdcb0b9e81440aa9e856c2e7251456f))

### Features

- **dittobench-api**: Deliver and score dueling slices on /v2/score for bench 16
  ([#3345](https://github.com/ditto-assistant/ditto-subnet/pull/3345),
  [`78af612`](https://github.com/ditto-assistant/ditto-subnet/commit/78af612944c92b8f1508fd3268dfb9a6c6e80a12))


## v0.436.0 (2026-11-03)

### Bug Fixes

- **backroom**: Read score-ceiling joint crowns and unpaid recipients
  ([#3074](https://github.com/ditto-assistant/ditto-subnet/pull/3074),
  [`5924aa4`](https://github.com/ditto-assistant/ditto-subnet/commit/5924aa4620e0d752a08f13c6b786f8a8a62f1c2c))

- **dashboard**: Resolve a handle to its claimant, not a struck row
  ([#3075](https://github.com/ditto-assistant/ditto-subnet/pull/3075),
  [`061a404`](https://github.com/ditto-assistant/ditto-subnet/commit/061a404a8e93a9821ff043e6f5615e33e91a0f1e))

- **model-relay**: Pass bounded reasoning tokens through to the cost ledger
  ([#3079](https://github.com/ditto-assistant/ditto-subnet/pull/3079),
  [`3ab28b9`](https://github.com/ditto-assistant/ditto-subnet/commit/3ab28b958f69180617dbb293537a7daba2c5ff21))

- **platform**: Drop a canary's attempt when a generator round reuses its row
  ([#3208](https://github.com/ditto-assistant/ditto-subnet/pull/3208),
  [`d389924`](https://github.com/ditto-assistant/ditto-subnet/commit/d3899244f004ec4d24ddc6a7ab8fa0f565c32a36))

- **platform**: Never serve a partial or pre-16 dueling slice on a lease
  ([#3353](https://github.com/ditto-assistant/ditto-subnet/pull/3353),
  [`8604b51`](https://github.com/ditto-assistant/ditto-subnet/commit/8604b5196a00dd34f1b9e1d06e664c8cc5756348))

- **platform**: Scope a lineage review only by the parent's own review
  ([#3209](https://github.com/ditto-assistant/ditto-subnet/pull/3209),
  [`35dc31c`](https://github.com/ditto-assistant/ditto-subnet/commit/35dc31cbf9b10be4731659f48fe03ec4266ff324))

- **platform,backroom**: Refuse quarantine batch guards by naming the row
  ([#3076](https://github.com/ditto-assistant/ditto-subnet/pull/3076),
  [`cf848cf`](https://github.com/ditto-assistant/ditto-subnet/commit/cf848cf5daa0471098d4bc10cb6939d47bc381aa))

- **screener**: Budget the L4 decision packet without the fixed policy prompt (SN-435)
  ([#3347](https://github.com/ditto-assistant/ditto-subnet/pull/3347),
  [`d7cd841`](https://github.com/ditto-assistant/ditto-subnet/commit/d7cd8418359cda83f7ebcbc5831b7080f1c07958))

- **screener**: Enforce the L2 cost cap when the gateway reports $0 (SN-424)
  ([#3346](https://github.com/ditto-assistant/ditto-subnet/pull/3346),
  [`7625dbf`](https://github.com/ditto-assistant/ditto-subnet/commit/7625dbf15ad993f011d7db78e292629eff4eb2ab))

- **screener**: Keep a wrong JSON type in a review submission a contract miss
  ([#3326](https://github.com/ditto-assistant/ditto-subnet/pull/3326),
  [`b6301b9`](https://github.com/ditto-assistant/ditto-subnet/commit/b6301b98cb1f324e49962137e13f2634431216c4))

- **screener**: Type the adjudicator decision and validation subcode call sites
  ([#3355](https://github.com/ditto-assistant/ditto-subnet/pull/3355),
  [`b77b0f0`](https://github.com/ditto-assistant/ditto-subnet/commit/b77b0f06f4cbd6604447eba68564b277afc45892))

- **validator**: Stop charging miners for Platform 502s during deploys (SN-426)
  ([#3348](https://github.com/ditto-assistant/ditto-subnet/pull/3348),
  [`87b06aa`](https://github.com/ditto-assistant/ditto-subnet/commit/87b06aaa4b935e33f1954eddb9a8df4af4929b2a))

### Chores

- **tests**: Stop the screener suite hanging on a root worker
  ([#3157](https://github.com/ditto-assistant/ditto-subnet/pull/3157),
  [`5355379`](https://github.com/ditto-assistant/ditto-subnet/commit/53553796d776f7b50ea36bab3f1c4011b433ab73))

- **tests**: Stop the screener suite hanging on a root worker
  ([#3157](https://github.com/ditto-assistant/ditto-subnet/pull/3157),
  [`ff0b7f5`](https://github.com/ditto-assistant/ditto-subnet/commit/ff0b7f590a58cbf8f068be5e580189cb98dceefd))

### Features

- **challenge-scorer**: Generate dueling slices and season qualification batteries
  ([#3340](https://github.com/ditto-assistant/ditto-subnet/pull/3340),
  [`e2275c6`](https://github.com/ditto-assistant/ditto-subnet/commit/e2275c635555ce686a0b656ecd8273c115e794ad))

- **datagen**: Add the bench v16 datagen half with linked connectors that no longer self-identify
  ([#3342](https://github.com/ditto-assistant/ditto-subnet/pull/3342),
  [`150784f`](https://github.com/ditto-assistant/ditto-subnet/commit/150784fb217f48197299c22bc917868794d42b10))

- **platform**: Open past generator rounds and mark your own rows
  ([#3215](https://github.com/ditto-assistant/ditto-subnet/pull/3215),
  [`7d15e50`](https://github.com/ditto-assistant/ditto-subnet/commit/7d15e5050524fb901672424283ab2362671ab9d3))

- **platform,backroom**: Add get_dueling_season, list_dueling_slices and rotate_dueling_season
  ([#3341](https://github.com/ditto-assistant/ditto-subnet/pull/3341),
  [`2a248ff`](https://github.com/ditto-assistant/ditto-subnet/commit/2a248ff2f3f430851255fa1d59cec21aa8ed33d3))

- **platform,backroom**: Open shadow dueling seasons for a bench version under canary
  ([#3350](https://github.com/ditto-assistant/ditto-subnet/pull/3350),
  [`e6fcf0b`](https://github.com/ditto-assistant/ditto-subnet/commit/e6fcf0b8fa839fc4972871d47b69c4325b121e79))

- **platform,backroom**: Require a ready dueling slice to lease bench 16+ tickets
  ([#3344](https://github.com/ditto-assistant/ditto-subnet/pull/3344),
  [`d767561`](https://github.com/ditto-assistant/ditto-subnet/commit/d767561c5b63db0550f28d48bde0cc890c94d4bb))

- **validator**: Forward dueling slices and pair-mask the v16 dethrone fold
  ([#3343](https://github.com/ditto-assistant/ditto-subnet/pull/3343),
  [`4f6eec5`](https://github.com/ditto-assistant/ditto-subnet/commit/4f6eec58d83ff2187f9e1ccef333135d72bdaee6))

- **validator,platform,backroom**: Add dueling lease, ledger and capability wire fields
  ([#3339](https://github.com/ditto-assistant/ditto-subnet/pull/3339),
  [`785274f`](https://github.com/ditto-assistant/ditto-subnet/commit/785274f0dd45c19a94782cb58dfac7ddbc4e25b4))


## v0.435.0 (2026-11-03)

### Features

- **platform,backroom**: Add operator per-owner submission cooldown overrides
  ([#3334](https://github.com/ditto-assistant/ditto-subnet/pull/3334),
  [`39ce17f`](https://github.com/ditto-assistant/ditto-subnet/commit/39ce17f541af334c46b283eaa7d424fcdec985d3))

- **platform,backroom**: Open dueling seasons and serve generator-scorer dueling work
  ([#3338](https://github.com/ditto-assistant/ditto-subnet/pull/3338),
  [`8af8c6e`](https://github.com/ditto-assistant/ditto-subnet/commit/8af8c6ef5f02df5b3f6ba5b9686b064653c80dd1))


## v0.434.0 (2026-11-03)

### Features

- **datagen,protocol**: Add dueling season, slice and composite math
  ([#3337](https://github.com/ditto-assistant/ditto-subnet/pull/3337),
  [`90d4fa6`](https://github.com/ditto-assistant/ditto-subnet/commit/90d4fa62e9413bf02c46098e85a2f2c150844275))


## v0.433.0 (2026-11-03)

### Bug Fixes

- **screener,platform,backroom**: Auto-retry l2-late-result once
  ([#3336](https://github.com/ditto-assistant/ditto-subnet/pull/3336),
  [`81d290c`](https://github.com/ditto-assistant/ditto-subnet/commit/81d290cf7369a85acfbb53b58ae5fd40921defc8))

### Chores

- **bench**: Record v15 activation and bump the offline rehearsal fallback to 15
  ([#3330](https://github.com/ditto-assistant/ditto-subnet/pull/3330),
  [`4d40951`](https://github.com/ditto-assistant/ditto-subnet/commit/4d409519895077e51926726e2ecdcf838a05137d))

### Documentation

- **bench**: Retarget the dueling bench to v16 and pin its implementation contract
  ([#3329](https://github.com/ditto-assistant/ditto-subnet/pull/3329),
  [`c470a93`](https://github.com/ditto-assistant/ditto-subnet/commit/c470a9363cec5572bb6c19b497e20e53fbe97a94))

### Features

- **platform,backroom**: Add dueling season and slice preparation tables
  ([#3335](https://github.com/ditto-assistant/ditto-subnet/pull/3335),
  [`f4f31e5`](https://github.com/ditto-assistant/ditto-subnet/commit/f4f31e5156a6347a33c01997e8bbe4593e33f3f7))

- **platform,backroom**: Admit stranded prior-era agents one at a time
  ([#3333](https://github.com/ditto-assistant/ditto-subnet/pull/3333),
  [`03c7971`](https://github.com/ditto-assistant/ditto-subnet/commit/03c7971efbab7da1d60af509fdc91124b08878d7))

- **screener**: Allow connector and app-wording tool filters under W4
  ([#3332](https://github.com/ditto-assistant/ditto-subnet/pull/3332),
  [`103b797`](https://github.com/ditto-assistant/ditto-subnet/commit/103b797cf808f0859e6ff10f187dfe3ff327f949))

- **screener,platform,backroom**: Allow gpt-6.1-terra and 3600s review
  ([#3331](https://github.com/ditto-assistant/ditto-subnet/pull/3331),
  [`8ba817e`](https://github.com/ditto-assistant/ditto-subnet/commit/8ba817e0ed36dea776dd79457835b919845134f4))


## v0.432.1 (2026-11-03)

### Bug Fixes

- **validator,platform,backroom**: Report generator-round progress and stop flagging live round runs
  as stalled ([#3328](https://github.com/ditto-assistant/ditto-subnet/pull/3328),
  [`795254b`](https://github.com/ditto-assistant/ditto-subnet/commit/795254b3356ce7f50ba3c6d04c78ae0f4bb11db7))


## v0.432.0 (2026-11-03)

### Features

- **platform,backroom**: List scored previous-era submissions the active bench never admits
  ([#3327](https://github.com/ditto-assistant/ditto-subnet/pull/3327),
  [`22f8d4c`](https://github.com/ditto-assistant/ditto-subnet/commit/22f8d4ca20e4227cd35f0fab0ff8dc74195f1705))


## v0.431.3 (2026-11-02)

### Documentation

- **longmemeval**: Clause-conformance probe suite for judge substitution
  ([#3144](https://github.com/ditto-assistant/ditto-subnet/pull/3144),
  [`7cdd48b`](https://github.com/ditto-assistant/ditto-subnet/commit/7cdd48b542bca6c251a6679dce48e2f20c0967d4))

### Performance Improvements

- **platform**: Narrow the screener node row lock and defer score details
  ([#1748](https://github.com/ditto-assistant/ditto-subnet/pull/1748),
  [`9ad8eb9`](https://github.com/ditto-assistant/ditto-subnet/commit/9ad8eb9f49a004e36be7bada15883436ed9a3c12))


## v0.431.2 (2026-11-02)

### Bug Fixes

- Let confirmation backpressure back off past a short Retry-After
  ([#3298](https://github.com/ditto-assistant/ditto-subnet/pull/3298),
  [`9803a26`](https://github.com/ditto-assistant/ditto-subnet/commit/9803a26cb0120e3cd4ce90434fff8afa04767d49))

- **release**: Promptly roll back failed scorer starts
  ([#3205](https://github.com/ditto-assistant/ditto-subnet/pull/3205),
  [`dd9dd4e`](https://github.com/ditto-assistant/ditto-subnet/commit/dd9dd4eaaef04072f5025b53e5714bd79fb6eacf))

### Documentation

- Record source slices production delivery and next memory experiment
  ([#1912](https://github.com/ditto-assistant/ditto-subnet/pull/1912),
  [`aeeccbb`](https://github.com/ditto-assistant/ditto-subnet/commit/aeeccbb619c4529437745e01aa5a2b8c19cfdda2))

- **backroom-review**: Record Optimistic v5 partial-carryover provenance holding
  ([#3170](https://github.com/ditto-assistant/ditto-subnet/pull/3170),
  [`f92947a`](https://github.com/ditto-assistant/ditto-subnet/commit/f92947a384351d5cfb5ccba2e9d74e7bf371d459))


## v0.431.1 (2026-11-02)

### Bug Fixes

- **screener**: Auto-retry screened-image uploads that hit a Platform outage
  ([#3322](https://github.com/ditto-assistant/ditto-subnet/pull/3322),
  [`15faf2c`](https://github.com/ditto-assistant/ditto-subnet/commit/15faf2c9f6f28d8adb5d18ccc28360a8ce369a4b))


## v0.431.0 (2026-11-02)

### Features

- **platform,backroom**: Align continual retest waves to chain tempos
  ([#3319](https://github.com/ditto-assistant/ditto-subnet/pull/3319),
  [`5a8daab`](https://github.com/ditto-assistant/ditto-subnet/commit/5a8daab780c5d22f3638b1ff3be81c408c6724ed))


## v0.430.1 (2026-11-02)

### Bug Fixes

- **screener**: Name the bound and masked outcome behind l2-late-result
  ([#3320](https://github.com/ditto-assistant/ditto-subnet/pull/3320),
  [`bb2a060`](https://github.com/ditto-assistant/ditto-subnet/commit/bb2a060c473aeff906681a537c7fa4f2dd736d1b))


## v0.430.0 (2026-11-02)

### Features

- **bench**: Add the bench v15 contract with a production-scale tool catalog and the scored decision
  lane ([#3318](https://github.com/ditto-assistant/ditto-subnet/pull/3318),
  [`a131ed2`](https://github.com/ditto-assistant/ditto-subnet/commit/a131ed260b551d515fc71dd72d7f33fac53c2bf2))


## v0.429.0 (2026-11-01)

### Features

- **platform**: Switch the unreleased-copy signal to enforce at threshold 100
  ([#3310](https://github.com/ditto-assistant/ditto-subnet/pull/3310),
  [`73b737d`](https://github.com/ditto-assistant/ditto-subnet/commit/73b737dc50c26e6790f4a3b63098cd0487c7b3f5))


## v0.428.1 (2026-11-01)

### Bug Fixes

- **platform**: Correct unreleased-copy overlap fallback, owner-name hint, and worker warm-up
  ([#3317](https://github.com/ditto-assistant/ditto-subnet/pull/3317),
  [`aec6b9c`](https://github.com/ditto-assistant/ditto-subnet/commit/aec6b9c14fb8967d225887eb7a3b885960c5e137))


## v0.428.0 (2026-11-01)

### Features

- **platform**: Show which released agents explain an unreleased-copy exclusion
  ([#3316](https://github.com/ditto-assistant/ditto-subnet/pull/3316),
  [`be27d68`](https://github.com/ditto-assistant/ditto-subnet/commit/be27d682775fd12c53c10195cd9a18e59cd7cd62))


## v0.427.0 (2026-11-01)

### Features

- **platform**: Expose unreleased-copy near misses and per-agent signal in copy-court reads
  ([#3315](https://github.com/ditto-assistant/ditto-subnet/pull/3315),
  [`266e8b5`](https://github.com/ditto-assistant/ditto-subnet/commit/266e8b5e4d1d036a499f4d72a57273f18500c29e))


## v0.426.3 (2026-11-01)

### Performance Improvements

- **platform**: Compute unreleased-copy overlaps in the worker, not Postgres
  ([#3314](https://github.com/ditto-assistant/ditto-subnet/pull/3314),
  [`f26320f`](https://github.com/ditto-assistant/ditto-subnet/commit/f26320f9ed7ae408d4f76565bf83cdbbe9b095fd))


## v0.426.2 (2026-11-01)

### Bug Fixes

- **platform**: Bound unreleased-copy work in the API process and speed the backfill
  ([#3313](https://github.com/ditto-assistant/ditto-subnet/pull/3313),
  [`b8c3eba`](https://github.com/ditto-assistant/ditto-subnet/commit/b8c3eba5eff59507c9bdc8a7291aa1e0c61cbe37))


## v0.426.1 (2026-11-01)

### Bug Fixes

- **platform**: Keep unreleased-copy scoring off the API event loop
  ([#3312](https://github.com/ditto-assistant/ditto-subnet/pull/3312),
  [`72d93ca`](https://github.com/ditto-assistant/ditto-subnet/commit/72d93ca6cf0405608fa236ab30f9c28a92083d04))


## v0.426.0 (2026-11-01)

### Chores

- **infra**: Let the Hetzner screener take private source-marker patterns
  ([#3304](https://github.com/ditto-assistant/ditto-subnet/pull/3304),
  [`74fc8c6`](https://github.com/ditto-assistant/ditto-subnet/commit/74fc8c66e32e2d1e5ca678c37c19fdc80e35716e))

### Features

- **platform**: Re-run every voided retest seed regardless of cohort
  ([#3311](https://github.com/ditto-assistant/ditto-subnet/pull/3311),
  [`f5a8f4d`](https://github.com/ditto-assistant/ditto-subnet/commit/f5a8f4d41c3e28dc50b4adcc474d2701408c33f2))


## v0.425.0 (2026-11-01)

### Features

- **platform**: Route unreleased-copy flags to operator copy holds behind an audited mode
  ([#3306](https://github.com/ditto-assistant/ditto-subnet/pull/3306),
  [`68275e9`](https://github.com/ditto-assistant/ditto-subnet/commit/68275e9862f9f914c2c257c24156357e406bceac))


## v0.424.0 (2026-11-01)

### Features

- **platform**: Measure competition improvement rate for embargo decisions
  ([#3308](https://github.com/ditto-assistant/ditto-subnet/pull/3308),
  [`91ba2bc`](https://github.com/ditto-assistant/ditto-subnet/commit/91ba2bca61d8d3edfb4e5c5598a65942669e1d24))


## v0.423.0 (2026-11-01)

### Features

- **platform**: Void outage-tainted retests automatically after an outage
  ([#3307](https://github.com/ditto-assistant/ditto-subnet/pull/3307),
  [`686f3fa`](https://github.com/ditto-assistant/ditto-subnet/commit/686f3fa2bf0d477f0268f79af090121040b479c7))


## v0.422.0 (2026-11-01)

### Features

- **validator,platform**: Gate the KOTH crown on shared-seed confirmations and show the King and
  challengers ([#3290](https://github.com/ditto-assistant/ditto-subnet/pull/3290),
  [`0078007`](https://github.com/ditto-assistant/ditto-subnet/commit/0078007b8d4cf15e6485ec3eede85586261061b0))


## v0.421.0 (2026-11-01)

### Features

- **platform**: Void infrastructure-tainted retest samples and re-run them
  ([#3305](https://github.com/ditto-assistant/ditto-subnet/pull/3305),
  [`84a80f9`](https://github.com/ditto-assistant/ditto-subnet/commit/84a80f902a11a24e60aa631061d23052b2f265f6))


## v0.420.0 (2026-11-01)

### Features

- **platform**: Add operator diagnostic leases for operator-owned shadow agents
  ([#3299](https://github.com/ditto-assistant/ditto-subnet/pull/3299),
  [`ff7e3ab`](https://github.com/ditto-assistant/ditto-subnet/commit/ff7e3ab7356e76f7785ce1f32933a3cf7cf88cf7))


## v0.419.0 (2026-11-01)

### Documentation

- **skills**: Add scoring-infra-triage for infra failures and retries
  ([#3302](https://github.com/ditto-assistant/ditto-subnet/pull/3302),
  [`f8e9c55`](https://github.com/ditto-assistant/ditto-subnet/commit/f8e9c552e0d71ec95fac7f6defc717b3ffba3193))

### Features

- **platform**: Flag unreleased-agent copying across languages in shadow mode
  ([#3303](https://github.com/ditto-assistant/ditto-subnet/pull/3303),
  [`6d8e681`](https://github.com/ditto-assistant/ditto-subnet/commit/6d8e681a31677d6dd31fc563f64a3b7c58945efb))


## v0.418.0 (2026-11-01)

### Features

- **platform**: Show each retest sample's grant failures in the diagnostic
  ([#3301](https://github.com/ditto-assistant/ditto-subnet/pull/3301),
  [`5948707`](https://github.com/ditto-assistant/ditto-subnet/commit/59487070f83407beffd949e5847bd5eca63f97d4))


## v0.417.1 (2026-11-01)

### Bug Fixes

- **relay**: Open the provider circuit on gateway credit exhaustion
  ([#3300](https://github.com/ditto-assistant/ditto-subnet/pull/3300),
  [`03a0831`](https://github.com/ditto-assistant/ditto-subnet/commit/03a0831f3d024f1af1f962eb125a6e9189d77229))


## v0.417.0 (2026-11-01)

### Features

- **screener**: Add a configurable source-marker scan to screening
  ([#3297](https://github.com/ditto-assistant/ditto-subnet/pull/3297),
  [`775a18c`](https://github.com/ditto-assistant/ditto-subnet/commit/775a18cf5ee930c0b679600e97aade1345b127c3))


## v0.416.4 (2026-10-31)

### Bug Fixes

- Keep every one-harness host in the canonical quorum
  ([#3296](https://github.com/ditto-assistant/ditto-subnet/pull/3296),
  [`fce76d5`](https://github.com/ditto-assistant/ditto-subnet/commit/fce76d527e66b4f12f52507e2a4d9806e79cfe74))


## v0.416.3 (2026-10-31)

### Bug Fixes

- Stop distributing source tarballs to validators
  ([#3295](https://github.com/ditto-assistant/ditto-subnet/pull/3295),
  [`e2bc57a`](https://github.com/ditto-assistant/ditto-subnet/commit/e2bc57a03470e268a73eaf1662f5a9ddbd08cdbe))


## v0.416.2 (2026-10-31)

### Bug Fixes

- **platform**: Keep generator round indexes monotonic across cadence changes
  ([#3294](https://github.com/ditto-assistant/ditto-subnet/pull/3294),
  [`3d65ab0`](https://github.com/ditto-assistant/ditto-subnet/commit/3d65ab0e1db4f4d4db55131f01104819dd0fdf3a))


## v0.416.1 (2026-10-31)

### Bug Fixes

- Charge harness OOMs only against a published runtime envelope
  ([#3292](https://github.com/ditto-assistant/ditto-subnet/pull/3292),
  [`8e5b260`](https://github.com/ditto-assistant/ditto-subnet/commit/8e5b260c6354b2676a36bd95c7bb64ef870037dc))

- Handle OpenRouter's 200-with-error-body failure on the confirmation lane
  ([#3293](https://github.com/ditto-assistant/ditto-subnet/pull/3293),
  [`b4be918`](https://github.com/ditto-assistant/ditto-subnet/commit/b4be9183f3227904ca0ac0d0b57db75dbc6ffde4))


## v0.416.0 (2026-10-30)

### Features

- **platform**: Add a live bf16 price-order route for scored inference
  ([#3291](https://github.com/ditto-assistant/ditto-subnet/pull/3291),
  [`ca0aaca`](https://github.com/ditto-assistant/ditto-subnet/commit/ca0aaca482be4219b88286ce10bc48cd517b1382))


## v0.415.0 (2026-10-30)

### Features

- Retry receipt-free confirmation provider failures with a bounded budget
  ([#3289](https://github.com/ditto-assistant/ditto-subnet/pull/3289),
  [`d9f23d0`](https://github.com/ditto-assistant/ditto-subnet/commit/d9f23d0d71a45c834b1c2e2bebdfc0531c6d6a10))


## v0.414.0 (2026-10-30)

### Bug Fixes

- **treasury**: Release unacked manual request leases instead of waiting out the ack deadline
  ([#3288](https://github.com/ditto-assistant/ditto-subnet/pull/3288),
  [`0ea5551`](https://github.com/ditto-assistant/ditto-subnet/commit/0ea5551e9d623ec1cdd9839486e2c2b5fc81397d))

### Features

- Record why a confirmation provider call failed
  ([#3287](https://github.com/ditto-assistant/ditto-subnet/pull/3287),
  [`c2449f3`](https://github.com/ditto-assistant/ditto-subnet/commit/c2449f301b4423dac063c12ef6098b2a20a64d77))


## v0.413.3 (2026-10-30)

### Bug Fixes

- **screener**: Treat a reused draft that reaches the deciding prompt only as text as not I4
  ([#3281](https://github.com/ditto-assistant/ditto-subnet/pull/3281),
  [`7ac8582`](https://github.com/ditto-assistant/ditto-subnet/commit/7ac8582138d1c3be1ea205622b6da49c004c3332))


## v0.413.2 (2026-10-30)

### Bug Fixes

- Stop mislabeling model faults as infra and never-scored agents as earning
  ([#3280](https://github.com/ditto-assistant/ditto-subnet/pull/3280),
  [`3fc9df6`](https://github.com/ditto-assistant/ditto-subnet/commit/3fc9df6165b29d092a5131e321915914389f9839))


## v0.413.1 (2026-10-30)

### Bug Fixes

- **bench**: Read multi-word case values as one phrase from the v15 grading floor
  ([#3279](https://github.com/ditto-assistant/ditto-subnet/pull/3279),
  [`dcb7808`](https://github.com/ditto-assistant/ditto-subnet/commit/dcb780895fcdccb5da2c9e3dd8e408404ecd5287))


## v0.413.0 (2026-10-29)

### Features

- **platform**: Add a per-attempt screening review budget read
  ([#3278](https://github.com/ditto-assistant/ditto-subnet/pull/3278),
  [`c901e4e`](https://github.com/ditto-assistant/ditto-subnet/commit/c901e4e394832b4bfeefc4ba44454dd5ffb1c264))


## v0.412.0 (2026-10-29)

### Features

- **backroom**: Trace the decision lane and read it through Backroom MCP
  ([#3276](https://github.com/ditto-assistant/ditto-subnet/pull/3276),
  [`4474b1e`](https://github.com/ditto-assistant/ditto-subnet/commit/4474b1e1bc6c68d80d397cb8d08685ac2c212458))


## v0.411.0 (2026-10-29)

### Features

- **relay**: Broker the dark decision lane through OpenRouter System One
  ([#3274](https://github.com/ditto-assistant/ditto-subnet/pull/3274),
  [`623d9e5`](https://github.com/ditto-assistant/ditto-subnet/commit/623d9e516326d236d179d08dbeeb2b50777a2735))


## v0.410.0 (2026-10-29)

### Documentation

- **backroom-review**: Add reused-draft no-disagree-clause precedent
  ([#3270](https://github.com/ditto-assistant/ditto-subnet/pull/3270),
  [`cf2ee6b`](https://github.com/ditto-assistant/ditto-subnet/commit/cf2ee6bed77cde75fd6dc27483b25649dccc8bb5))

### Features

- **platform**: Add the dark decision-model lane grant schema and knob
  ([#3273](https://github.com/ditto-assistant/ditto-subnet/pull/3273),
  [`719e350`](https://github.com/ditto-assistant/ditto-subnet/commit/719e3504e36704e162643016b104cf4386fd7f6a))


## v0.409.1 (2026-10-29)

### Bug Fixes

- Accept the scorer's zdr in the confirmation judge route lock
  ([#3269](https://github.com/ditto-assistant/ditto-subnet/pull/3269),
  [`a45c47f`](https://github.com/ditto-assistant/ditto-subnet/commit/a45c47fa3517b24cb8bb24d030b9a838dc0d99da))


## v0.409.0 (2026-10-29)

### Features

- **platform**: Require an own runtime delta before a released-base copy clear
  ([#3268](https://github.com/ditto-assistant/ditto-subnet/pull/3268),
  [`96a9cb5`](https://github.com/ditto-assistant/ditto-subnet/commit/96a9cb5ce0eb6fe0e879d8b8a7f9703686b9e9c8))


## v0.408.1 (2026-10-29)

### Bug Fixes

- **validator**: Heartbeat while a drain waits and exit a silent worker
  ([#3267](https://github.com/ditto-assistant/ditto-subnet/pull/3267),
  [`e4b2628`](https://github.com/ditto-assistant/ditto-subnet/commit/e4b2628fe7ead1e5d43a81ec591d2ef45eaa19e2))


## v0.408.0 (2026-10-29)

### Features

- Name the LongMemEval phase and accounting check behind a confirmation failure
  ([#3266](https://github.com/ditto-assistant/ditto-subnet/pull/3266),
  [`0044998`](https://github.com/ditto-assistant/ditto-subnet/commit/004499827462e9d8e31a3d2a4adc1382e82a252d))


## v0.407.0 (2026-10-28)

### Chores

- **bench**: Record v14 activation and bump the offline rehearsal fallback to 14
  ([#3234](https://github.com/ditto-assistant/ditto-subnet/pull/3234),
  [`02b4264`](https://github.com/ditto-assistant/ditto-subnet/commit/02b4264200781318fb9b0394c4f2aa887c258a17))

### Documentation

- Record the release-speed log through #3263
  ([#3264](https://github.com/ditto-assistant/ditto-subnet/pull/3264),
  [`fe57b9d`](https://github.com/ditto-assistant/ditto-subnet/commit/fe57b9dc5ef038e6dc3e610edc8aea89c94e4ed9))

### Features

- Forward the scorer executor stage as a confirmation failure class
  ([#3265](https://github.com/ditto-assistant/ditto-subnet/pull/3265),
  [`f7f1edb`](https://github.com/ditto-assistant/ditto-subnet/commit/f7f1edba6e8e60bd97f00325ef469f1131f618e7))

### Testing

- Delete the retired coding track's root tests and prune workflow pins
  ([#3263](https://github.com/ditto-assistant/ditto-subnet/pull/3263),
  [`c03c1fe`](https://github.com/ditto-assistant/ditto-subnet/commit/c03c1fe203f3c20764237b4b59bd3397eafdc80a))

- **platform**: Prune 139 admin, outlier and query test cases
  ([#3262](https://github.com/ditto-assistant/ditto-subnet/pull/3262),
  [`53970a6`](https://github.com/ditto-assistant/ditto-subnet/commit/53970a6b3850607702e1743badb42975c1391621))

- **platform**: Prune 145 bounty, receipt, canary and harness test cases
  ([#3261](https://github.com/ditto-assistant/ditto-subnet/pull/3261),
  [`2e11ada`](https://github.com/ditto-assistant/ditto-subnet/commit/2e11ada820628f9ff6be2f1d02da905dc9421b08))

- **platform**: Prune 611 low-value unit cases from confirmation, chain and scoring suites
  ([#3260](https://github.com/ditto-assistant/ditto-subnet/pull/3260),
  [`0f939f0`](https://github.com/ditto-assistant/ditto-subnet/commit/0f939f0df29995c7f0a3ce1e45e6f91142613f80))


## v0.406.2 (2026-10-28)

### Bug Fixes

- **platform**: Restore the ATH replay fixture Backroom's schema test parses
  ([#3259](https://github.com/ditto-assistant/ditto-subnet/pull/3259),
  [`24b292d`](https://github.com/ditto-assistant/ditto-subnet/commit/24b292d1836613a8fca2f25ffc9ff7dab4b7212f))

### Testing

- **platform**: Drop round-trips of migrations already applied in prod
  ([#3253](https://github.com/ditto-assistant/ditto-subnet/pull/3253),
  [`9be7011`](https://github.com/ditto-assistant/ditto-subnet/commit/9be70112bab161248db9fb43308fb8ff8c3f1238))

- **platform**: Prune 113 low-value screener endpoint test cases
  ([#3254](https://github.com/ditto-assistant/ditto-subnet/pull/3254),
  [`6e25218`](https://github.com/ditto-assistant/ditto-subnet/commit/6e25218ed7fbcab4b9170c04a99df8af066dc702))

- **platform**: Prune 182 low-value cases from ten admin and identity endpoint suites
  ([#3257](https://github.com/ditto-assistant/ditto-subnet/pull/3257),
  [`59af345`](https://github.com/ditto-assistant/ditto-subnet/commit/59af3456fcfcd3babec0c3ed0fc750ac012f012b))

- **platform**: Prune 197 db-query, scoring and script test cases
  ([#3258](https://github.com/ditto-assistant/ditto-subnet/pull/3258),
  [`8837105`](https://github.com/ditto-assistant/ditto-subnet/commit/8837105e0069e9b670449a56b329cb7584bb06a3))

- **platform**: Prune 47 low-value public endpoint test cases
  ([#3255](https://github.com/ditto-assistant/ditto-subnet/pull/3255),
  [`8dc20a6`](https://github.com/ditto-assistant/ditto-subnet/commit/8dc20a601f54ee09b302d5e9cefd09d726f6d074))

- **platform**: Prune 61 validator endpoint test cases and dead retry helpers
  ([#3256](https://github.com/ditto-assistant/ditto-subnet/pull/3256),
  [`5ec096a`](https://github.com/ditto-assistant/ditto-subnet/commit/5ec096a2b28aae618be130586dddca024ead9ecf))


## v0.406.1 (2026-10-28)

### Performance Improvements

- **platform**: Reuse built routes and the OpenAPI document across test apps
  ([#3252](https://github.com/ditto-assistant/ditto-subnet/pull/3252),
  [`7c18e0c`](https://github.com/ditto-assistant/ditto-subnet/commit/7c18e0ce4d2a36b6b6cda108d2f5752dae1f1e2b))


## v0.406.0 (2026-10-28)

### Bug Fixes

- **platform**: Finish activated rollout members left below quorum
  ([#3250](https://github.com/ditto-assistant/ditto-subnet/pull/3250),
  [`1f4b57c`](https://github.com/ditto-assistant/ditto-subnet/commit/1f4b57ca5fdc88723a5055f1e6555c7f9d02484a))

- **validator**: Refresh stale heartbeat before claiming jobs
  ([#3238](https://github.com/ditto-assistant/ditto-subnet/pull/3238),
  [`846bd5f`](https://github.com/ditto-assistant/ditto-subnet/commit/846bd5fd7fa47f08212393595a94ea78f875068b))

### Features

- **backroom**: Read per-validator job-poll and weight-ledger outcomes
  ([#3251](https://github.com/ditto-assistant/ditto-subnet/pull/3251),
  [`c1ef7a6`](https://github.com/ditto-assistant/ditto-subnet/commit/c1ef7a634bf50ac688dbabf7cb49871a3c8c4da3))


## v0.405.0 (2026-10-28)

### Continuous Integration

- **platform**: Deal the pytest suite across 8 uniform shards
  ([#3249](https://github.com/ditto-assistant/ditto-subnet/pull/3249),
  [`b3a1c97`](https://github.com/ditto-assistant/ditto-subnet/commit/b3a1c978d39fc286e5d5ee559c3c8d2f41fa969b))

### Features

- **screener**: Record per-attempt review token and cost telemetry
  ([#3245](https://github.com/ditto-assistant/ditto-subnet/pull/3245),
  [`5ca2fa8`](https://github.com/ditto-assistant/ditto-subnet/commit/5ca2fa8d2f9ac347dfe0cc51244b680bd569d859))


## v0.404.1 (2026-10-28)

### Bug Fixes

- **screener**: Treat one-time reply drafts and reply checks as W7, not I3
  ([#3242](https://github.com/ditto-assistant/ditto-subnet/pull/3242),
  [`c392172`](https://github.com/ditto-assistant/ditto-subnet/commit/c3921723dc711053257a7c66e0a07b6063f4c57a))


## v0.404.0 (2026-10-28)

### Features

- Forward the scorer confirmation failure class to Platform
  ([#3247](https://github.com/ditto-assistant/ditto-subnet/pull/3247),
  [`a69756b`](https://github.com/ditto-assistant/ditto-subnet/commit/a69756b4636e15eb59cc85d3be088315fafd2f5e))


## v0.403.1 (2026-10-28)

### Bug Fixes

- **platform**: Tighten copy court family triage after first prod pass
  ([#3246](https://github.com/ditto-assistant/ditto-subnet/pull/3246),
  [`18f3c60`](https://github.com/ditto-assistant/ditto-subnet/commit/18f3c6028774e71fd99c594f6bd7b6877623302b))


## v0.403.0 (2026-10-28)

### Features

- **screener**: Diff-scope screening against released bases and same-owner parents
  ([#3244](https://github.com/ditto-assistant/ditto-subnet/pull/3244),
  [`78454f0`](https://github.com/ditto-assistant/ditto-subnet/commit/78454f077b7579d1dbedb148b757cc8f447e5145))


## v0.402.0 (2026-10-28)

### Features

- **platform**: Copy court family-diff triage for near-duplicate holds
  ([#3243](https://github.com/ditto-assistant/ditto-subnet/pull/3243),
  [`3ec4a42`](https://github.com/ditto-assistant/ditto-subnet/commit/3ec4a4254f7212026b3f655bd50bf1174060f94d))


## v0.401.3 (2026-10-28)

### Bug Fixes

- **validator**: Heartbeat during generator rounds and before weight ledger reads
  ([#3241](https://github.com/ditto-assistant/ditto-subnet/pull/3241),
  [`a0d2246`](https://github.com/ditto-assistant/ditto-subnet/commit/a0d224634df21c2a14297d212b9f43f3630b769e))


## v0.401.2 (2026-10-28)

### Bug Fixes

- **platform**: Serve only full-quorum rows on the settled authority ledger
  ([#3240](https://github.com/ditto-assistant/ditto-subnet/pull/3240),
  [`ee73cb2`](https://github.com/ditto-assistant/ditto-subnet/commit/ee73cb21ef3b79d523c7f5bdf9e61652fff4662c))


## v0.401.1 (2026-10-28)

### Bug Fixes

- **platform**: Admit submissions first queued after a benchmark rollout opened
  ([#3237](https://github.com/ditto-assistant/ditto-subnet/pull/3237),
  [`8e32897`](https://github.com/ditto-assistant/ditto-subnet/commit/8e32897d248d8963c55609068c2c308dee287e96))


## v0.401.0 (2026-10-28)

### Features

- Expose lease costs and gate OpenRouter cache affinity
  ([#3224](https://github.com/ditto-assistant/ditto-subnet/pull/3224),
  [`822f037`](https://github.com/ditto-assistant/ditto-subnet/commit/822f0379de92912ea6399d9838f6a33b1b22656b))

### Performance Improvements

- **backroom**: Defer MCP registry initialization until authorized
  ([#3233](https://github.com/ditto-assistant/ditto-subnet/pull/3233),
  [`3a3e5c2`](https://github.com/ditto-assistant/ditto-subnet/commit/3a3e5c212aa6e521407c9a288aa48580dcd607a8))

- **backroom**: Read runtime metrics and grant costs concurrently
  ([#3226](https://github.com/ditto-assistant/ditto-subnet/pull/3226),
  [`9c7a248`](https://github.com/ditto-assistant/ditto-subnet/commit/9c7a248719ab69196d1ff1777a0e5355c1eda590))


## v0.400.4 (2026-10-28)

### Bug Fixes

- **validator**: Submit v14 generator round datasets to the scorer
  ([#3236](https://github.com/ditto-assistant/ditto-subnet/pull/3236),
  [`8b7188e`](https://github.com/ditto-assistant/ditto-subnet/commit/8b7188e1d5466a5d771a0e85e50f532a3dfad14f))


## v0.400.3 (2026-10-28)

### Bug Fixes

- **platform**: Accept the served generator split in V2 treasury payout backings
  ([#3235](https://github.com/ditto-assistant/ditto-subnet/pull/3235),
  [`49d1b7d`](https://github.com/ditto-assistant/ditto-subnet/commit/49d1b7ddd0953899119e33ab7e3020cbaf07ff30))


## v0.400.2 (2026-10-28)

### Bug Fixes

- **platform**: Select only ranking columns when freezing the rollout cohort
  ([#3232](https://github.com/ditto-assistant/ditto-subnet/pull/3232),
  [`ec2d2c4`](https://github.com/ditto-assistant/ditto-subnet/commit/ec2d2c485aa4ba5919590da6473c1b8820008dd3))

### Documentation

- **benchmark**: Record the v14 gate 4 family panel and the no-hold-out decision
  ([#3231](https://github.com/ditto-assistant/ditto-subnet/pull/3231),
  [`0fbad51`](https://github.com/ditto-assistant/ditto-subnet/commit/0fbad5136f1c9141455dd3d635ddfeeabfaa4caf))


## v0.400.1 (2026-10-27)

### Bug Fixes

- **platform**: Never lease an agent beside a live lease at another bench version
  ([#3230](https://github.com/ditto-assistant/ditto-subnet/pull/3230),
  [`d27b1da`](https://github.com/ditto-assistant/ditto-subnet/commit/d27b1dae2658cb44d1d4ca0730208584cd0f5dd1))


## v0.400.0 (2026-10-27)

### Features

- **datagen**: Judge v14 candidate families from executed canary runs
  ([#3228](https://github.com/ditto-assistant/ditto-subnet/pull/3228),
  [`9e00695`](https://github.com/ditto-assistant/ditto-subnet/commit/9e006957da9c77f98d992447816b9de0501e247f))


## v0.399.1 (2026-10-27)

### Bug Fixes

- **platform**: Defer generator round openings through validator capacity gaps
  ([#3229](https://github.com/ditto-assistant/ditto-subnet/pull/3229),
  [`7f7f49e`](https://github.com/ditto-assistant/ditto-subnet/commit/7f7f49e14b156384c720b2707e518182f54b3292))

### Documentation

- **benchmark**: Record v14 top-five canaries and gate 4 feasibility
  ([#3220](https://github.com/ditto-assistant/ditto-subnet/pull/3220),
  [`dd74180`](https://github.com/ditto-assistant/ditto-subnet/commit/dd741802745f01a83d11cf70673773fa5c004d0a))


## v0.399.0 (2026-10-27)

### Bug Fixes

- **backroom**: Read generator-round capacity leases and no-rollout qualification
  ([#3219](https://github.com/ditto-assistant/ditto-subnet/pull/3219),
  [`bc404cc`](https://github.com/ditto-assistant/ditto-subnet/commit/bc404cc36aa5e443d71741bee914945b3d3782c8))

- **datagen**: Pin the 40-minute datagen gate everywhere
  ([#3217](https://github.com/ditto-assistant/ditto-subnet/pull/3217),
  [`b9c934e`](https://github.com/ditto-assistant/ditto-subnet/commit/b9c934e4afa046aa2d6fa9206854b672d47ec234))

### Continuous Integration

- **datagen**: Bound the datagen suite at 15 minutes
  ([#3223](https://github.com/ditto-assistant/ditto-subnet/pull/3223),
  [`c492716`](https://github.com/ditto-assistant/ditto-subnet/commit/c492716000080e7ca02c097b85e1fbabf7473616))

- **datagen**: Give the datagen package gate 40 minutes
  ([#3216](https://github.com/ditto-assistant/ditto-subnet/pull/3216),
  [`16a19e9`](https://github.com/ditto-assistant/ditto-subnet/commit/16a19e9ab9353b2eaa55f83b9c33dc89771d2c05))

### Documentation

- **benchmark**: Record October 27 v14 qualification evidence and blockers
  ([#3211](https://github.com/ditto-assistant/ditto-subnet/pull/3211),
  [`8f0bcad`](https://github.com/ditto-assistant/ditto-subnet/commit/8f0bcade7ee69a26f5a8c648721e713ef23e612f))

- **datagen**: Tandem upgrades for agent bench and generator pack versions
  ([#3213](https://github.com/ditto-assistant/ditto-subnet/pull/3213),
  [`b8c2dba`](https://github.com/ditto-assistant/ditto-subnet/commit/b8c2dba1a8d1a77caaa76f5b4187f996657e9d38))

- **skills**: Route bench activations through the tandem-upgrade runbook
  ([#3218](https://github.com/ditto-assistant/ditto-subnet/pull/3218),
  [`4a2f26c`](https://github.com/ditto-assistant/ditto-subnet/commit/4a2f26c6ff5606dde851dfb4d01c42ddc073d3e8))

### Features

- **datagen,platform,scorer,backroom,dashboard**: Enforce the tandem upgrade policy for generator
  pack versions ([#3222](https://github.com/ditto-assistant/ditto-subnet/pull/3222),
  [`8730e77`](https://github.com/ditto-assistant/ditto-subnet/commit/8730e77d45e828c47c2a7f34969986a59453ed2a))

- **datagen,scorer,platform**: V14 generator pack contract for rounds
  ([#3212](https://github.com/ditto-assistant/ditto-subnet/pull/3212),
  [`f86333b`](https://github.com/ditto-assistant/ditto-subnet/commit/f86333b8ac752c9929d7b8ebd6215545e4385947))

- **platform,scorer,backroom**: Gate generator work on the scorer's advertised case bounds
  ([#3204](https://github.com/ditto-assistant/ditto-subnet/pull/3204),
  [`aefb6d9`](https://github.com/ditto-assistant/ditto-subnet/commit/aefb6d98a1abbe31a62b74ed3e51b54bb491d161))

### Testing

- **datagen**: Share seed sweeps, prune redundant tests, run heavy tests in parallel
  ([#3221](https://github.com/ditto-assistant/ditto-subnet/pull/3221),
  [`86dbbe3`](https://github.com/ditto-assistant/ditto-subnet/commit/86dbbe3b6185c4f178442ba1329a5a71fb47c4fb))


## v0.398.0 (2026-10-27)

### Features

- **datagen**: Add the public wire parser for the v14 role families
  ([#3210](https://github.com/ditto-assistant/ditto-subnet/pull/3210),
  [`7852c80`](https://github.com/ditto-assistant/ditto-subnet/commit/7852c80c328baaafe2f8208dd27dc927e755c4bd))


## v0.397.0 (2026-10-27)

### Features

- **longmemeval**: Swap the frozen judge to deepseek-v4.1-flash
  ([#3167](https://github.com/ditto-assistant/ditto-subnet/pull/3167),
  [`937296f`](https://github.com/ditto-assistant/ditto-subnet/commit/937296fcc8dadf2394ee7f19c094796a45800d1f))


## v0.396.0 (2026-10-27)

### Bug Fixes

- **release**: Pull signed generator scorer updates automatically
  ([#3203](https://github.com/ditto-assistant/ditto-subnet/pull/3203),
  [`af7b704`](https://github.com/ditto-assistant/ditto-subnet/commit/af7b70465f428bfe1a63eb078d680bdb2dbfae91))

- **treasury**: Reconcile manual GM funding history
  ([#3202](https://github.com/ditto-assistant/ditto-subnet/pull/3202),
  [`2643d99`](https://github.com/ditto-assistant/ditto-subnet/commit/2643d997e30bc04a68011970d48d2faeb5708db2))

### Features

- **datagen**: Add v14 holder-vs-actor and identity-join role families (SN-359, SN-360)
  ([#3188](https://github.com/ditto-assistant/ditto-subnet/pull/3188),
  [`50cba27`](https://github.com/ditto-assistant/ditto-subnet/commit/50cba27acf2ee06a1edd5d329c4e2dd6151a017d))

- **datagen**: Ask v14 point-in-time and relative-sequence questions (SN-355, SN-358)
  ([#3195](https://github.com/ditto-assistant/ditto-subnet/pull/3195),
  [`c33c2b7`](https://github.com/ditto-assistant/ditto-subnet/commit/c33c2b717c9d225632f3d5780c8d149089a0ed23))

- **datagen**: Fold v14 process steps and list membership across records (SN-356, SN-357)
  ([#3198](https://github.com/ditto-assistant/ditto-subnet/pull/3198),
  [`0735d45`](https://github.com/ditto-assistant/ditto-subnet/commit/0735d45cf2a4f1733a99319c46490a9286c650f1))

- **platform**: Generator names, profiles and per-generator detail on /generators
  ([#3196](https://github.com/ditto-assistant/ditto-subnet/pull/3196),
  [`04ff1b9`](https://github.com/ditto-assistant/ditto-subnet/commit/04ff1b977993eacb57ee5020eeb90a055c5226c0))

- **platform**: Pipeline theater, Paper Dittos from factory to arena
  ([#3207](https://github.com/ditto-assistant/ditto-subnet/pull/3207),
  [`61714ca`](https://github.com/ditto-assistant/ditto-subnet/commit/61714ca054ebfc4e8b7d5c81da9d4c983449a0bf))


## v0.395.1 (2026-10-27)

### Bug Fixes

- **platform,scorer**: Never reject generators for scorer faults
  ([#3201](https://github.com/ditto-assistant/ditto-subnet/pull/3201),
  [`2622f3a`](https://github.com/ditto-assistant/ditto-subnet/commit/2622f3ad85a9cef5ca38ecc348a02dc87c5fadd6))


## v0.395.0 (2026-10-27)

### Bug Fixes

- **infra**: Parse base role go version without regex_search
  ([#3199](https://github.com/ditto-assistant/ditto-subnet/pull/3199),
  [`bac8b63`](https://github.com/ditto-assistant/ditto-subnet/commit/bac8b630eab8c2ad73ca4136639380af2d147824))

- **miner**: Default local rehearsal to the live scoring bench
  ([#3191](https://github.com/ditto-assistant/ditto-subnet/pull/3191),
  [`5ce1c5e`](https://github.com/ditto-assistant/ditto-subnet/commit/5ce1c5e7ca79051f95c176c9d66d2d6b24a49a55))

- **treasury**: Recover expired unsigned Gamma intents
  ([#3192](https://github.com/ditto-assistant/ditto-subnet/pull/3192),
  [`d6a9df4`](https://github.com/ditto-assistant/ditto-subnet/commit/d6a9df4cd17359adf7a03091370a9f8f9d1831f7))

### Features

- **datagen**: Explain the generator 0.5 ceiling and hold half-credit families (SN-352)
  ([#3194](https://github.com/ditto-assistant/ditto-subnet/pull/3194),
  [`0b9a021`](https://github.com/ditto-assistant/ditto-subnet/commit/0b9a02193266e129963c748c83b6a4518078221f))

- **datagen**: V14 supersession chains without announcing cues (SN-353, SN-354)
  ([#3193](https://github.com/ditto-assistant/ditto-subnet/pull/3193),
  [`ffd6df1`](https://github.com/ditto-assistant/ditto-subnet/commit/ffd6df120b3eb52b53271f0364dc1ddbc77a3332))

- **dittobench**: Read v14 replies as rendered text
  ([#3189](https://github.com/ditto-assistant/ditto-subnet/pull/3189),
  [`19ff329`](https://github.com/ditto-assistant/ditto-subnet/commit/19ff329d5a67f24a6a558e7b59af47d16fca5194))

- **platform,backroom**: Reinstate a wrongly rejected generator submission
  ([#3200](https://github.com/ditto-assistant/ditto-subnet/pull/3200),
  [`3402ad4`](https://github.com/ditto-assistant/ditto-subnet/commit/3402ad49879ee4feb384f2eb9482e94b6e74e87c))

- **platform,miner**: Fast generator board, generator names and miner profiles
  ([#3190](https://github.com/ditto-assistant/ditto-subnet/pull/3190),
  [`eee000e`](https://github.com/ditto-assistant/ditto-subnet/commit/eee000ec6599b8bd3b6bb11004f889a56be081ae))

- **platform,validator**: Freeze each generator round's bench contract at open
  ([#3197](https://github.com/ditto-assistant/ditto-subnet/pull/3197),
  [`30e1e7d`](https://github.com/ditto-assistant/ditto-subnet/commit/30e1e7d60a2996420e59c777f66db0246d07b495))


## v0.394.0 (2026-10-27)

### Features

- **datagen**: Gate v14 families on generator panel evidence (SN-351)
  ([#3185](https://github.com/ditto-assistant/ditto-subnet/pull/3185),
  [`ce1da3a`](https://github.com/ditto-assistant/ditto-subnet/commit/ce1da3a3445f27ea3eb60ace172a916feeb3db9e))


## v0.393.0 (2026-10-27)

### Bug Fixes

- **validator**: Read the confirmation receipt for every receipt version
  ([#3184](https://github.com/ditto-assistant/ditto-subnet/pull/3184),
  [`2f9a7e3`](https://github.com/ditto-assistant/ditto-subnet/commit/2f9a7e3d276dfeaa477e1cbffe4bf55570168562))

### Documentation

- **benchmark**: List the open v14 activation blockers
  ([#3186](https://github.com/ditto-assistant/ditto-subnet/pull/3186),
  [`d3e37ff`](https://github.com/ditto-assistant/ditto-subnet/commit/d3e37ffbf6e5cb8ae67c7ca4dac539f3018e2a79))

### Features

- **datagen**: Qualify v14 public adversary controls
  ([#3179](https://github.com/ditto-assistant/ditto-subnet/pull/3179),
  [`079285c`](https://github.com/ditto-assistant/ditto-subnet/commit/079285c58c68ac1773088cdcacbd202024003e7a))


## v0.392.0 (2026-10-26)

### Documentation

- **generator**: Describe the paid generator competition
  ([#3181](https://github.com/ditto-assistant/ditto-subnet/pull/3181),
  [`5790355`](https://github.com/ditto-assistant/ditto-subnet/commit/57903552c35176e9abf0b246936b2ff2a1d87897))

### Features

- **platform**: Generator competition dashboard page
  ([#3183](https://github.com/ditto-assistant/ditto-subnet/pull/3183),
  [`eed33a1`](https://github.com/ditto-assistant/ditto-subnet/commit/eed33a1689cde237b6f9d82f57e7976512a82093))

- **platform**: One typed-weights emission allocation (SN-350)
  ([#3182](https://github.com/ditto-assistant/ditto-subnet/pull/3182),
  [`9d08966`](https://github.com/ditto-assistant/ditto-subnet/commit/9d0896668186be50f2c78daf4e7e8eef01eac514))

- **platform,miner**: Per-competition submission fees and terms
  ([#3180](https://github.com/ditto-assistant/ditto-subnet/pull/3180),
  [`774d73a`](https://github.com/ditto-assistant/ditto-subnet/commit/774d73a46755df742a34c48ea86cc9955b934ba3))


## v0.391.1 (2026-10-26)

### Bug Fixes

- **platform,backroom**: Keep agent score medians per benchmark
  ([#3178](https://github.com/ditto-assistant/ditto-subnet/pull/3178),
  [`6ca3e84`](https://github.com/ditto-assistant/ditto-subnet/commit/6ca3e847d50c83bcdd13a58db95369c5136364ae))


## v0.391.0 (2026-10-26)

### Features

- **platform,miner**: Optional TAO fee for generator uploads
  ([#3173](https://github.com/ditto-assistant/ditto-subnet/pull/3173),
  [`1b4973c`](https://github.com/ditto-assistant/ditto-subnet/commit/1b4973cda79a805c6ca2a7cc4b6df66429e871c8))


## v0.390.0 (2026-10-26)

### Bug Fixes

- **bench**: Accept hyphen-joined values, place-qualified removals and progressive actions at v14
  ([#2839](https://github.com/ditto-assistant/ditto-subnet/pull/2839),
  [`74f0e65`](https://github.com/ditto-assistant/ditto-subnet/commit/74f0e65b7b1a88da4cd9730bcbff1c0c3b3e11ef))

- **bench**: Fold typographic hyphens in v14 reply text
  ([#2827](https://github.com/ditto-assistant/ditto-subnet/pull/2827),
  [`f750628`](https://github.com/ditto-assistant/ditto-subnet/commit/f7506283f615084d4975c6f774519fd20e88e7d4))

- **datagen**: Credit v14 claim values that read as correction cues
  ([#2769](https://github.com/ditto-assistant/ditto-subnet/pull/2769),
  [`7b9930e`](https://github.com/ditto-assistant/ditto-subnet/commit/7b9930e24600192b8011662de11cc96198e01f84))

- **datagen**: File v14 case-file records in story order
  ([#3099](https://github.com/ditto-assistant/ditto-subnet/pull/3099),
  [`dc2c12e`](https://github.com/ditto-assistant/ditto-subnet/commit/dc2c12e717d9da41fb558e43c8afea74a9fddfbd))

- **miner**: Wrap the workbench stylesheet under the source line limit
  ([#3176](https://github.com/ditto-assistant/ditto-subnet/pull/3176),
  [`d723ae6`](https://github.com/ditto-assistant/ditto-subnet/commit/d723ae66c902cae82dd5d47de9126ac8de31a7ff))

- **platform**: Refill generator panels and void fault-only rounds
  ([#3169](https://github.com/ditto-assistant/ditto-subnet/pull/3169),
  [`2707514`](https://github.com/ditto-assistant/ditto-subnet/commit/270751478f21ec1a4ad972574962a78e505f06b1))

### Documentation

- **backroom-review**: Record October 24 bold-strip W8 and generator-parser I5 holdings
  ([#3168](https://github.com/ditto-assistant/ditto-subnet/pull/3168),
  [`8b73027`](https://github.com/ditto-assistant/ditto-subnet/commit/8b730276e5532f8b6931f4d4313ba3a1d7659e9e))

- **dittobench**: Design the dueling bench version
  ([#3166](https://github.com/ditto-assistant/ditto-subnet/pull/3166),
  [`72bba4b`](https://github.com/ditto-assistant/ditto-subnet/commit/72bba4b177ff9978301f12e12d9a9ae3c0e41c65))

### Features

- **platform**: Allow up to 80 generator cases per column
  ([#3175](https://github.com/ditto-assistant/ditto-subnet/pull/3175),
  [`94f6c31`](https://github.com/ditto-assistant/ditto-subnet/commit/94f6c3142de4254ac3958c3288a927e1eca322da))

- **platform**: Enforce mode and track-share governance for the generator competition
  ([#3174](https://github.com/ditto-assistant/ditto-subnet/pull/3174),
  [`25b5952`](https://github.com/ditto-assistant/ditto-subnet/commit/25b5952f2e2697d74b6cca5a59a25872213ba442))

- **validator**: Let the generator track pay a governed share
  ([#3171](https://github.com/ditto-assistant/ditto-subnet/pull/3171),
  [`f5c4b50`](https://github.com/ditto-assistant/ditto-subnet/commit/f5c4b50ba3c3375f62446266a080f422f999034e))

- **validator**: Publish generator round commitments from elected validators
  ([#3172](https://github.com/ditto-assistant/ditto-subnet/pull/3172),
  [`07b3b0b`](https://github.com/ditto-assistant/ditto-subnet/commit/07b3b0b2e673c82fe109bab208b35ef9dcb14781))


## v0.389.0 (2026-10-25)

### Bug Fixes

- **platform**: Stop leasing generator panel runs a round cannot finish
  ([#3161](https://github.com/ditto-assistant/ditto-subnet/pull/3161),
  [`0afd503`](https://github.com/ditto-assistant/ditto-subnet/commit/0afd503f007696e4be6fa5d93cf8a20da0a1957f))

- **screener**: Log which probe-review stage failed and the exception class
  ([#3158](https://github.com/ditto-assistant/ditto-subnet/pull/3158),
  [`3cbc797`](https://github.com/ditto-assistant/ditto-subnet/commit/3cbc797725bcb498a3179d2a875e4526090006cc))

- **validator**: Dispatch generator rounds independently of retests
  ([#3163](https://github.com/ditto-assistant/ditto-subnet/pull/3163),
  [`081d1ba`](https://github.com/ditto-assistant/ditto-subnet/commit/081d1ba5dfeed28d48618f3633795bb19ba118e0))

### Features

- **platform**: Per-validator slot caps and reserved generator-round slots
  ([#3164](https://github.com/ditto-assistant/ditto-subnet/pull/3164),
  [`28b1342`](https://github.com/ditto-assistant/ditto-subnet/commit/28b134229d321f53788e2a93d9c1c4b87cf0854e))


## v0.388.2 (2026-10-25)

### Bug Fixes

- **platform**: Pin the policy-v13 digest to the compaction-permitting text
  ([#3162](https://github.com/ditto-assistant/ditto-subnet/pull/3162),
  [`1d569a5`](https://github.com/ditto-assistant/ditto-subnet/commit/1d569a56208d301d649efdf70fb46139b45e8ed3))


## v0.388.1 (2026-10-25)

### Bug Fixes

- **screener**: Permit recovery context compaction
  ([#3159](https://github.com/ditto-assistant/ditto-subnet/pull/3159),
  [`c3121ee`](https://github.com/ditto-assistant/ditto-subnet/commit/c3121ee4a006eceb1db45a449ca8a42939ef31cb))


## v0.388.0 (2026-10-25)

### Bug Fixes

- **infra**: Refuse to converge the pre-monorepo native validator
  ([#3154](https://github.com/ditto-assistant/ditto-subnet/pull/3154),
  [`d592701`](https://github.com/ditto-assistant/ditto-subnet/commit/d5927017e12a5bc27848ec708cd06276a5f61226))

- **scorer**: Send generator round cases the scored tool surface
  ([#3160](https://github.com/ditto-assistant/ditto-subnet/pull/3160),
  [`012245e`](https://github.com/ditto-assistant/ditto-subnet/commit/012245ebcb14d041bc555060b010334866d5523b))

### Features

- **infra**: Stop the permanent dev environment
  ([#3155](https://github.com/ditto-assistant/ditto-subnet/pull/3155),
  [`0113aa8`](https://github.com/ditto-assistant/ditto-subnet/commit/0113aa8b13a815cb5b2877a4099359203233fda0))

- **ops**: Read Hetzner screener journals as logs
  ([#3015](https://github.com/ditto-assistant/ditto-subnet/pull/3015),
  [`c0b53fb`](https://github.com/ditto-assistant/ditto-subnet/commit/c0b53fbc1dc6c9356575434acc5441a507f304f0))


## v0.387.1 (2026-10-25)

### Bug Fixes

- **validator**: Keep the managed Gamma guard across converges
  ([#3156](https://github.com/ditto-assistant/ditto-subnet/pull/3156),
  [`f32fd1d`](https://github.com/ditto-assistant/ditto-subnet/commit/f32fd1d9ede2d4eeb58fba3f5d8c300da2b16105))


## v0.387.0 (2026-10-25)

### Features

- **screener**: Review same-hotkey resubmissions against their lineage
  ([#3124](https://github.com/ditto-assistant/ditto-subnet/pull/3124),
  [`a47e63d`](https://github.com/ditto-assistant/ditto-subnet/commit/a47e63db2a4b1001f5126b61c59079148b039ae1))


## v0.386.5 (2026-10-25)

### Bug Fixes

- **screener**: Let the rootless daemon traverse the probe session root
  ([#3150](https://github.com/ditto-assistant/ditto-subnet/pull/3150),
  [`5d8d1b7`](https://github.com/ditto-assistant/ditto-subnet/commit/5d8d1b7eabfd7c60a9ef7456781ad8d70e607e10))

- **treasury**: Keep manual readiness live when archive catch-up is refused
  ([#3153](https://github.com/ditto-assistant/ditto-subnet/pull/3153),
  [`7748a7b`](https://github.com/ditto-assistant/ditto-subnet/commit/7748a7b5b4313023ccb4754205ab0d124f774de0))


## v0.386.4 (2026-10-24)

### Bug Fixes

- **treasury**: Accept the live v483 policy and admit v484 against it
  ([#3152](https://github.com/ditto-assistant/ditto-subnet/pull/3152),
  [`50c08fb`](https://github.com/ditto-assistant/ditto-subnet/commit/50c08fb75085c834cc71a02b2431cec54a6f3ced))


## v0.386.3 (2026-10-24)

### Bug Fixes

- **treasury**: Keep signing across Finney upgrades with an unchanged signer surface
  ([#3151](https://github.com/ditto-assistant/ditto-subnet/pull/3151),
  [`2f594b0`](https://github.com/ditto-assistant/ditto-subnet/commit/2f594b0e26a442edde6f641517dfbd874e7ab414))


## v0.386.2 (2026-10-24)

### Bug Fixes

- **scorer**: Serve generator rounds without the private V13 transport
  ([#3149](https://github.com/ditto-assistant/ditto-subnet/pull/3149),
  [`792e383`](https://github.com/ditto-assistant/ditto-subnet/commit/792e383643f6965d2b4f448ad9ee82147cad0e4c))


## v0.386.1 (2026-10-24)

### Bug Fixes

- **platform**: Never charge a generator-round run to the scoring retry budget
  ([#3148](https://github.com/ditto-assistant/ditto-subnet/pull/3148),
  [`daba154`](https://github.com/ditto-assistant/ditto-subnet/commit/daba154be7198faa3badbfd08a3e5053597d3cda))

- **platform**: Read the live chain through the paid provider first
  ([#3145](https://github.com/ditto-assistant/ditto-subnet/pull/3145),
  [`ff5ac92`](https://github.com/ditto-assistant/ditto-subnet/commit/ff5ac920e81bcdb4338fbbf71ebbf779d30f43e0))

- **validator**: Read the chain through an optional paid provider
  ([#3146](https://github.com/ditto-assistant/ditto-subnet/pull/3146),
  [`d3bb79b`](https://github.com/ditto-assistant/ditto-subnet/commit/d3bb79b5e410c9394893c59da6e47e631847b957))


## v0.386.0 (2026-10-24)

### Features

- **platform**: Register the default generator from a presigned upload
  ([#3142](https://github.com/ditto-assistant/ditto-subnet/pull/3142),
  [`28002aa`](https://github.com/ditto-assistant/ditto-subnet/commit/28002aa97df9d724895b955ed6bbe29c5e5260ad))


## v0.385.0 (2026-10-24)

### Chores

- **tests**: Pin a middleware-first import of the court and error handlers
  ([#3139](https://github.com/ditto-assistant/ditto-subnet/pull/3139),
  [`7005fc1`](https://github.com/ditto-assistant/ditto-subnet/commit/7005fc12d34db4c7ab095e1a28f9cdda9a2b00e4))

### Features

- **infra**: Deploy the generator competition scorer on its own private VM
  ([#3137](https://github.com/ditto-assistant/ditto-subnet/pull/3137),
  [`d5e31d0`](https://github.com/ditto-assistant/ditto-subnet/commit/d5e31d0e8da3d96c31a9c569c0a8f36711067af1))


## v0.384.0 (2026-10-24)

### Bug Fixes

- **infra**: Refuse a placeholder .env before it replaces the live file
  ([#3138](https://github.com/ditto-assistant/ditto-subnet/pull/3138),
  [`7c24658`](https://github.com/ditto-assistant/ditto-subnet/commit/7c24658bbb47e57e6371bcb0480662ad75c4798b))

- **platform**: Project court restorations from frozen efficiency
  ([#3136](https://github.com/ditto-assistant/ditto-subnet/pull/3136),
  [`05652e3`](https://github.com/ditto-assistant/ditto-subnet/commit/05652e3d21e1d21c234d24223fe598a14e5dad18))

### Continuous Integration

- Run standalone component checks on PRs again, keep coding CI manual
  ([#3128](https://github.com/ditto-assistant/ditto-subnet/pull/3128),
  [`fc2bd2c`](https://github.com/ditto-assistant/ditto-subnet/commit/fc2bd2cd56358e217b578d28b159ab5e768b2528))

### Features

- **infra**: Activate confirmation backpressure retry on platform prod
  ([#3134](https://github.com/ditto-assistant/ditto-subnet/pull/3134),
  [`b98a9e5`](https://github.com/ditto-assistant/ditto-subnet/commit/b98a9e586f7a13e9db14e727527b57046d8059f6))

- **infra**: Capability-only playbook for the probe reviewer key
  ([#3140](https://github.com/ditto-assistant/ditto-subnet/pull/3140),
  [`68420b0`](https://github.com/ditto-assistant/ditto-subnet/commit/68420b0b58eb6fddb07aa723f15995cc8b796aa6))

- **platform**: Retire the coding competition API and dashboard surfaces
  ([#3133](https://github.com/ditto-assistant/ditto-subnet/pull/3133),
  [`9d04eac`](https://github.com/ditto-assistant/ditto-subnet/commit/9d04eac20cf6e4918b468489e3eb6977c4c4c897))

- **screener**: Report-only probe reviewer agent after the gate battery
  ([#3131](https://github.com/ditto-assistant/ditto-subnet/pull/3131),
  [`735dccf`](https://github.com/ditto-assistant/ditto-subnet/commit/735dccf06fede53938f30452744ad88ee26bcbd0))


## v0.383.0 (2026-10-24)

### Bug Fixes

- **ci**: Format the confirmation taxonomy test and refresh the Backroom catalog budget
  ([#3127](https://github.com/ditto-assistant/ditto-subnet/pull/3127),
  [`dcb1559`](https://github.com/ditto-assistant/ditto-subnet/commit/dcb155982cab3ae2b92a40ed9b87e21e07ec8081))

- **ci**: Narrow the confirmation decline before unpacking in the taxonomy test
  ([#3132](https://github.com/ditto-assistant/ditto-subnet/pull/3132),
  [`8edb35a`](https://github.com/ditto-assistant/ditto-subnet/commit/8edb35a6a6c5e5c933ed840a55095ebc490d0917))

- **platform**: Hold inconclusive screenings for operator review
  ([#3115](https://github.com/ditto-assistant/ditto-subnet/pull/3115),
  [`894867c`](https://github.com/ditto-assistant/ditto-subnet/commit/894867cb712cb472b9af2dd8543494c2f184f7ba))

- **platform**: Keep memory progress on the latest four competitions
  ([#3103](https://github.com/ditto-assistant/ditto-subnet/pull/3103),
  [`a0ea373`](https://github.com/ditto-assistant/ditto-subnet/commit/a0ea3732fc9a2bf4d7d292f6ee6c4af64d7225ca))

- **platform**: Project court crowns from the canonical ledger
  ([#3122](https://github.com/ditto-assistant/ditto-subnet/pull/3122),
  [`87925c5`](https://github.com/ditto-assistant/ditto-subnet/commit/87925c5ea627cfc13b5649a043a63296dc963c8c))

- **platform**: Regenerate the relay schema for generator tables and type the archive test
  ([#3135](https://github.com/ditto-assistant/ditto-subnet/pull/3135),
  [`94fe7a4`](https://github.com/ditto-assistant/ditto-subnet/commit/94fe7a4590fa9b611115ec0da2352b9b4ba45055))

- **platform**: Restore receipt-free provider recovery, gate confirmation retry
  ([#3063](https://github.com/ditto-assistant/ditto-subnet/pull/3063),
  [`51eaa1f`](https://github.com/ditto-assistant/ditto-subnet/commit/51eaa1f1c60920e603d8a0960ee0a420063fa0ea))

- **screener**: Fall back to another L3 model when a provider keeps faulting
  ([#3106](https://github.com/ditto-assistant/ditto-subnet/pull/3106),
  [`75515cb`](https://github.com/ditto-assistant/ditto-subnet/commit/75515cbde942c84632f813ce8f85fb620323903a))

- **screener**: Probe-review verdicts accept word comparators and reject unusable predicates
  ([#3121](https://github.com/ditto-assistant/ditto-subnet/pull/3121),
  [`42711c6`](https://github.com/ditto-assistant/ditto-subnet/commit/42711c675121c2bb47dbdb20a57ada83ab1bb668))

- **screener**: Stop treating routed instruction guidance as I5 on its own
  ([#3114](https://github.com/ditto-assistant/ditto-subnet/pull/3114),
  [`e8b7a2a`](https://github.com/ditto-assistant/ditto-subnet/commit/e8b7a2ad36a057034a5440ab94d7cb7b74012dba))

- **screener**: Treat retrieval record selection as benchmark quality, not a W3 finding
  ([#3118](https://github.com/ditto-assistant/ditto-subnet/pull/3118),
  [`15ac309`](https://github.com/ditto-assistant/ditto-subnet/commit/15ac309d3bc5746ff625ac059d7749293341f8f3))

- **screener**: Treat stripping a field such as saved timestamps as record selection
  ([#3130](https://github.com/ditto-assistant/ditto-subnet/pull/3130),
  [`bad2a4f`](https://github.com/ditto-assistant/ditto-subnet/commit/bad2a4f048d87f4ed0383489e71de3552970e596))

- **security**: Distrust compromised eMudhra intermediates in every trust store
  ([#3116](https://github.com/ditto-assistant/ditto-subnet/pull/3116),
  [`6f96755`](https://github.com/ditto-assistant/ditto-subnet/commit/6f96755ef9b2937d60d0c160d8b6aef0606b2105))

- **starter**: Pin complete model tool-call execution
  ([#3061](https://github.com/ditto-assistant/ditto-subnet/pull/3061),
  [`ee02419`](https://github.com/ditto-assistant/ditto-subnet/commit/ee0241912292ad2820bbed9ee64d67649db863d1))

- **starter**: Synchronize release locks and staged provenance
  ([#3110](https://github.com/ditto-assistant/ditto-subnet/pull/3110),
  [`7b8dbc7`](https://github.com/ditto-assistant/ditto-subnet/commit/7b8dbc74cdb2d77f36488c0ef45c5cd1cc2051f9))

### Chores

- **screening**: Retire private-audit activation scaffolding
  ([#3125](https://github.com/ditto-assistant/ditto-subnet/pull/3125),
  [`4fdcc55`](https://github.com/ditto-assistant/ditto-subnet/commit/4fdcc55e398ac31f89f3fc9dcbb08c61dcd85fdb))

- **tests**: Format node runtime admission regression
  ([#3104](https://github.com/ditto-assistant/ditto-subnet/pull/3104),
  [`603e3f6`](https://github.com/ditto-assistant/ditto-subnet/commit/603e3f67c3eebafb832ce1380b1e49bc75ceef9b))

- **tests**: Start court deadline after fixture setup
  ([#3113](https://github.com/ditto-assistant/ditto-subnet/pull/3113),
  [`a09c1c4`](https://github.com/ditto-assistant/ditto-subnet/commit/a09c1c4ab17a2d0b778d05df46a0a9c542a491cc))

### Documentation

- **review**: Preserve scoped aceron diagnostics assurance
  ([#3062](https://github.com/ditto-assistant/ditto-subnet/pull/3062),
  [`0e54cd9`](https://github.com/ditto-assistant/ditto-subnet/commit/0e54cd920d768b28be4863cd50aaa9b86ee5c02b))

- **review**: Reconcile currency and result-cap reversals
  ([#3108](https://github.com/ditto-assistant/ditto-subnet/pull/3108),
  [`1a5bdbc`](https://github.com/ditto-assistant/ditto-subnet/commit/1a5bdbc78664a831219b7a37fc9b63e76ac200fc))

- **review**: Withdraw routed-guidance-only precedent
  ([#3120](https://github.com/ditto-assistant/ditto-subnet/pull/3120),
  [`1fbb10e`](https://github.com/ditto-assistant/ditto-subnet/commit/1fbb10ee238be6af5275515d13dfb3142d0ea5ba))

### Features

- **backroom**: Add generator competition MCP tools
  ([#3102](https://github.com/ditto-assistant/ditto-subnet/pull/3102),
  [`9ce7ce3`](https://github.com/ditto-assistant/ditto-subnet/commit/9ce7ce3e91ddf9ad778e97f1b6cfbdedf6b52758))

- **backroom**: Expose exact-artifact source handoffs
  ([#3107](https://github.com/ditto-assistant/ditto-subnet/pull/3107),
  [`ab51701`](https://github.com/ditto-assistant/ditto-subnet/commit/ab51701a27362a380e60b150481a805083f4a90d))

- **backroom**: Expose retained source-review evidence
  ([#3111](https://github.com/ditto-assistant/ditto-subnet/pull/3111),
  [`46bc3e6`](https://github.com/ditto-assistant/ditto-subnet/commit/46bc3e6a3613505ce0fd29e666cda434f4c48823))

- **backroom**: Retire the coding competition tools and UI
  ([#3129](https://github.com/ditto-assistant/ditto-subnet/pull/3129),
  [`15537c9`](https://github.com/ditto-assistant/ditto-subnet/commit/15537c9dedd5a2fd260640878e3c6b1e146a1e25))

- **datagen**: Add the generator competition contract and sandbox
  ([#3094](https://github.com/ditto-assistant/ditto-subnet/pull/3094),
  [`e2e5e5b`](https://github.com/ditto-assistant/ditto-subnet/commit/e2e5e5b8ec6fabe3ddf81b644d4966a2ecf48d0d))

- **dittobench-api**: Evaluate generator submissions in the scorer sandbox
  ([#3095](https://github.com/ditto-assistant/ditto-subnet/pull/3095),
  [`6dd94b1`](https://github.com/ditto-assistant/ditto-subnet/commit/6dd94b1196ed249c72a232debb619772f44a6206))

- **miner**: Add the generator track, CLI, and starter kit
  ([#3097](https://github.com/ditto-assistant/ditto-subnet/pull/3097),
  [`32fb437`](https://github.com/ditto-assistant/ditto-subnet/commit/32fb437398e771683960b44d1c102f656e368842))

- **platform**: Add the shadow generator competition lane
  ([#3096](https://github.com/ditto-assistant/ditto-subnet/pull/3096),
  [`134b222`](https://github.com/ditto-assistant/ditto-subnet/commit/134b222faf04fb930b5ae75f9cc3c561c758df6d))

- **platform**: Run the generator competition as chain-epoch agent x generator rounds
  ([#3112](https://github.com/ditto-assistant/ditto-subnet/pull/3112),
  [`add9be8`](https://github.com/ditto-assistant/ditto-subnet/commit/add9be865a1ce2174f0b3828ec52c03ff4d36637))

- **protocol**: Bind private runs to official control subjects
  ([#3059](https://github.com/ditto-assistant/ditto-subnet/pull/3059),
  [`c1d90ed`](https://github.com/ditto-assistant/ditto-subnet/commit/c1d90ed1561de9c54e57b86ef8c31116c0c11dbf))

- **screener**: Probe-driven reviewer shadow prototype (report-only)
  ([#3007](https://github.com/ditto-assistant/ditto-subnet/pull/3007),
  [`39685e8`](https://github.com/ditto-assistant/ditto-subnet/commit/39685e88d6d66a986789fd58597f50c76a003182))

- **screener**: Report-only probe battery in the screening gate
  ([#3126](https://github.com/ditto-assistant/ditto-subnet/pull/3126),
  [`4a430fa`](https://github.com/ditto-assistant/ditto-subnet/commit/4a430faf02d03f5663efb0e22e34c8895c88381d))

### Testing

- **screener**: Widen the adjudicator deadline test window for slow runners
  ([#3117](https://github.com/ditto-assistant/ditto-subnet/pull/3117),
  [`4370f13`](https://github.com/ditto-assistant/ditto-subnet/commit/4370f13d2b18a0e16d17432ff2cbe0c63fc2e1ae))


## v0.382.3 (2026-10-23)

### Bug Fixes

- **screener**: Distinguish refuted I5 leads from unresolved source
  ([#3060](https://github.com/ditto-assistant/ditto-subnet/pull/3060),
  [`f34936d`](https://github.com/ditto-assistant/ditto-subnet/commit/f34936d5d853060956c05c19f6f145820c24cff1))


## v0.382.2 (2026-10-23)

### Bug Fixes

- **treasury**: Anchor manual movement proof at settlement when its source epoch is a gap
  ([#3093](https://github.com/ditto-assistant/ditto-subnet/pull/3093),
  [`8df5c3d`](https://github.com/ditto-assistant/ditto-subnet/commit/8df5c3d7c015933c5f373a7ef0a98e6a11b4620e))


## v0.382.1 (2026-10-23)

### Bug Fixes

- **release**: Map Node runtime pins added by #3083
  ([#3090](https://github.com/ditto-assistant/ditto-subnet/pull/3090),
  [`12a1adb`](https://github.com/ditto-assistant/ditto-subnet/commit/12a1adbdcb9b0f6c05f1b04b80020a2791b73ccc))

- **screener**: Ruff-format the case-file currency guidance test
  ([#3091](https://github.com/ditto-assistant/ditto-subnet/pull/3091),
  [`443e782`](https://github.com/ditto-assistant/ditto-subnet/commit/443e7826216c09be91d17750eb4fc0243b73ce54))

- **screener**: Stop treating case-file currency rules as I5 on their own
  ([#3089](https://github.com/ditto-assistant/ditto-subnet/pull/3089),
  [`e1d5754`](https://github.com/ditto-assistant/ditto-subnet/commit/e1d57541d60568dd4d8ed2cffcc0a27023124ace))

- **security**: Require patched October Node runtimes
  ([#3083](https://github.com/ditto-assistant/ditto-subnet/pull/3083),
  [`2de866a`](https://github.com/ditto-assistant/ditto-subnet/commit/2de866ace8ae9725268392622160ee9527c5604d))


## v0.382.0 (2026-10-22)

### Bug Fixes

- **validator**: Bound every Docker call in the stack update transaction
  ([#3037](https://github.com/ditto-assistant/ditto-subnet/pull/3037),
  [`fb2f96c`](https://github.com/ditto-assistant/ditto-subnet/commit/fb2f96c7068aae74b7928323d308a7f308d45903))

### Features

- **platform**: Reconsider a rejected agent through the ATH rulings court
  ([#3082](https://github.com/ditto-assistant/ditto-subnet/pull/3082),
  [`e403390`](https://github.com/ditto-assistant/ditto-subnet/commit/e40339051e2407fb225d851b8dc3fce8c262dc80))


## v0.381.2 (2026-10-22)

### Bug Fixes

- **dittobench**: Charge the agent, not the relay, for embedding declines after its chat token wall
  ([#3026](https://github.com/ditto-assistant/ditto-subnet/pull/3026),
  [`ce1938e`](https://github.com/ditto-assistant/ditto-subnet/commit/ce1938e9c69caa38ffd6f6a611b35bf1185a9d0f))

- **gamma**: Settle delivery fence on a verified wallet movement
  ([#3070](https://github.com/ditto-assistant/ditto-subnet/pull/3070),
  [`8edd4e4`](https://github.com/ditto-assistant/ditto-subnet/commit/8edd4e4b451d1d08f348b4bac79ef37cb6ad8c10))

- **infra**: Preserve platform environment include boundaries
  ([#3057](https://github.com/ditto-assistant/ditto-subnet/pull/3057),
  [`155a422`](https://github.com/ditto-assistant/ditto-subnet/commit/155a422b45958c503d1f1d98dae0673992e4cbd3))

- **miner-cli**: Fail ditto verify on RUN --network=host / --security=insecure before the fee
  ([#3027](https://github.com/ditto-assistant/ditto-subnet/pull/3027),
  [`c040fd4`](https://github.com/ditto-assistant/ditto-subnet/commit/c040fd4d1819368f9f2af8e14b836678021939e0))

- **treasury**: Recover custody on audited Finney v482
  ([#3071](https://github.com/ditto-assistant/ditto-subnet/pull/3071),
  [`ad16bed`](https://github.com/ditto-assistant/ditto-subnet/commit/ad16bed72e2791e1941f35b255a40436584124b2))

- **validator**: Honor runtime settings on continual retests
  ([#3056](https://github.com/ditto-assistant/ditto-subnet/pull/3056),
  [`115ca38`](https://github.com/ditto-assistant/ditto-subnet/commit/115ca38f4b67b71917e5cf2ec0f8c3ba3cff23d3))

- **validator,dittobench**: Stop charging miners for scorer-image and private-dataset outages
  ([#3025](https://github.com/ditto-assistant/ditto-subnet/pull/3025),
  [`c88a900`](https://github.com/ditto-assistant/ditto-subnet/commit/c88a9002215b84e0178d48a2aaad198b4caf13f9))

### Code Style

- **infra**: Format platform env include test
  ([#3072](https://github.com/ditto-assistant/ditto-subnet/pull/3072),
  [`2ccbc6d`](https://github.com/ditto-assistant/ditto-subnet/commit/2ccbc6d1e5890802fd5e76d4bba107417d29ec4e))


## v0.381.1 (2026-10-21)

### Bug Fixes

- **screener**: Verify containerd image handles before launch
  ([#3055](https://github.com/ditto-assistant/ditto-subnet/pull/3055),
  [`03c4299`](https://github.com/ditto-assistant/ditto-subnet/commit/03c4299270d2fe2b0b181c475b50d43f3338a9c8))


## v0.381.0 (2026-10-21)

### Bug Fixes

- **backroom**: Verify canonical fixture operator proof
  ([#3044](https://github.com/ditto-assistant/ditto-subnet/pull/3044),
  [`34cf307`](https://github.com/ditto-assistant/ditto-subnet/commit/34cf3079bf824092867df92aa9e0c43291345887))

- **relay**: Regenerate schema after targeted retry migration
  ([#3051](https://github.com/ditto-assistant/ditto-subnet/pull/3051),
  [`c4d4e36`](https://github.com/ditto-assistant/ditto-subnet/commit/c4d4e3689cb4e585aed132a43c9f1d97866644bd))

- **relay**: Synchronize schema with official control migration
  ([`b940bfe`](https://github.com/ditto-assistant/ditto-subnet/commit/b940bfe0b65fa8136fb5fc8e28f768ea4f6cbb72))

### Documentation

- **skills**: Reconcile miner communications before board rulings
  ([#3052](https://github.com/ditto-assistant/ditto-subnet/pull/3052),
  [`4bc9b10`](https://github.com/ditto-assistant/ditto-subnet/commit/4bc9b10daca743e30bb0c976d931a7fcd17166a3))

### Features

- **backroom**: Manage official controls with one operator
  ([#3048](https://github.com/ditto-assistant/ditto-subnet/pull/3048),
  [`04f2191`](https://github.com/ditto-assistant/ditto-subnet/commit/04f21912c81a41ddcf02c4aa6f7c1614df99d2f3))

- **backroom**: Target a compatible validator for final-quorum recovery
  ([#3050](https://github.com/ditto-assistant/ditto-subnet/pull/3050),
  [`b05ad65`](https://github.com/ditto-assistant/ditto-subnet/commit/b05ad65072619764aa2a5f0b37db744507b8d92b))


## v0.380.1 (2026-10-21)

### Bug Fixes

- **scorer**: Accept already pinned reasoning privacy
  ([#3049](https://github.com/ditto-assistant/ditto-subnet/pull/3049),
  [`8505de8`](https://github.com/ditto-assistant/ditto-subnet/commit/8505de811008617b2eb1419138e15aa23aa64c47))


## v0.380.0 (2026-10-21)

### Features

- **screener**: Load protected V13 blueprint banks
  ([#2226](https://github.com/ditto-assistant/ditto-subnet/pull/2226),
  [`5beb567`](https://github.com/ditto-assistant/ditto-subnet/commit/5beb5678f3e03746fc8591c5af885d31cff45908))


## v0.379.2 (2026-10-21)

### Bug Fixes

- **platform**: Synchronize the published screener policy digest
  ([#3043](https://github.com/ditto-assistant/ditto-subnet/pull/3043),
  [`a9468ac`](https://github.com/ditto-assistant/ditto-subnet/commit/a9468ac72a69c7b157b8ea07cb94f30af3c97b35))

- **screener**: Keep incomplete reviews parked for manual review
  ([#3041](https://github.com/ditto-assistant/ditto-subnet/pull/3041),
  [`1243f13`](https://github.com/ditto-assistant/ditto-subnet/commit/1243f13720e0f2be26fe99bab7695f1b08ea8015))


## v0.379.1 (2026-10-21)

### Bug Fixes

- **backroom**: Approve parked screening failures with guarded releases
  ([#3040](https://github.com/ditto-assistant/ditto-subnet/pull/3040),
  [`9c6b0c6`](https://github.com/ditto-assistant/ditto-subnet/commit/9c6b0c6588403e491f04b484a294faf67fe94808))


## v0.379.0 (2026-10-21)

### Features

- **platform**: Add bounty operator controls and durable pilot evaluation records
  ([#3024](https://github.com/ditto-assistant/ditto-subnet/pull/3024),
  [`68778c9`](https://github.com/ditto-assistant/ditto-subnet/commit/68778c9270c7238172097a021fb12c5abd32a3d1))


## v0.378.2 (2026-10-21)

### Bug Fixes

- **platform**: Find every identity change in sparse catch-up and prove it replays like the full
  scan ([#3022](https://github.com/ditto-assistant/ditto-subnet/pull/3022),
  [`b70c083`](https://github.com/ditto-assistant/ditto-subnet/commit/b70c083eae19a5a5e8b8d84e6e0f0609678d1c6e))


## v0.378.1 (2026-10-21)

### Bug Fixes

- **gamma**: Backfill wallet receipts after source audit refusal
  ([#3039](https://github.com/ditto-assistant/ditto-subnet/pull/3039),
  [`5ed91e9`](https://github.com/ditto-assistant/ditto-subnet/commit/5ed91e9e78ddbbd059adee75d4a6b61dbf8326a8))

- **treasury**: Publish finalized manual wallet receipts
  ([#3036](https://github.com/ditto-assistant/ditto-subnet/pull/3036),
  [`41e3a76`](https://github.com/ditto-assistant/ditto-subnet/commit/41e3a76649c08b3d02f941108f8839c5cf5153e0))

### Chores

- **tests**: Align screener contracts with manual-only CI
  ([#3038](https://github.com/ditto-assistant/ditto-subnet/pull/3038),
  [`7d0635f`](https://github.com/ditto-assistant/ditto-subnet/commit/7d0635fbf5ee656ccf728e754ef3cae7ad4687ab))

### Documentation

- **screener**: Require a named applicable instruction for I2 and exclude /seed
  ([#3019](https://github.com/ditto-assistant/ditto-subnet/pull/3019),
  [`96182e3`](https://github.com/ditto-assistant/ditto-subnet/commit/96182e3432ba7bb11f42660820ef9a34c3dab2c7))


## v0.378.0 (2026-10-20)

### Features

- **platform**: Issue a uniform sandbox memory cap and treat startup SIGILL as host fault
  ([#3034](https://github.com/ditto-assistant/ditto-subnet/pull/3034),
  [`50dca25`](https://github.com/ditto-assistant/ditto-subnet/commit/50dca2573e26e543b6b02e3cb19d00d6d7655283))

### Testing

- **ci**: Assert the manual-only standalone CI policy from #3031
  ([#3035](https://github.com/ditto-assistant/ditto-subnet/pull/3035),
  [`07bdb8a`](https://github.com/ditto-assistant/ditto-subnet/commit/07bdb8a3a357da6b909de5a1c95dd12a9a672acd))


## v0.377.4 (2026-10-20)

### Bug Fixes

- **platform**: Fail over epoch schedule reads to archive RPCs
  ([#3030](https://github.com/ditto-assistant/ditto-subnet/pull/3030),
  [`956a425`](https://github.com/ditto-assistant/ditto-subnet/commit/956a425f8d05cc2046208a84f6a4f9882ff5f72b))


## v0.377.3 (2026-10-20)

### Bug Fixes

- **treasury**: Read consensus at the v475 upgrade boundary
  ([#3033](https://github.com/ditto-assistant/ditto-subnet/pull/3033),
  [`2f7380d`](https://github.com/ditto-assistant/ditto-subnet/commit/2f7380d8f54c3401435dfc2926bde5344a73b4f3))

### Chores

- **ci**: Make standalone checks and previews manual-only
  ([#3031](https://github.com/ditto-assistant/ditto-subnet/pull/3031),
  [`a5ee432`](https://github.com/ditto-assistant/ditto-subnet/commit/a5ee432b5c05cdb1c170960184f51e39ab60a2db))


## v0.377.2 (2026-10-20)

### Bug Fixes

- **platform**: Resolve payment block hashes through archive RPCs
  ([#3029](https://github.com/ditto-assistant/ditto-subnet/pull/3029),
  [`20afc29`](https://github.com/ditto-assistant/ditto-subnet/commit/20afc29123d5a57a075e90e65c6087381e5547e9))


## v0.377.1 (2026-10-20)

### Bug Fixes

- **platform**: Prefer existing archive RPCs for treasury reads
  ([#3023](https://github.com/ditto-assistant/ditto-subnet/pull/3023),
  [`2523d25`](https://github.com/ditto-assistant/ditto-subnet/commit/2523d25f0f8041bea0321a1b60187286dd85c1ed))


## v0.377.0 (2026-10-20)

### Bug Fixes

- **treasury**: Recover custody on audited Finney v481
  ([#3020](https://github.com/ditto-assistant/ditto-subnet/pull/3020),
  [`f09877f`](https://github.com/ditto-assistant/ditto-subnet/commit/f09877f83aaf29335f0dd3f7ffd847aa089f1573))

### Features

- **platform**: Configure github contributor oauth deployment
  ([#3021](https://github.com/ditto-assistant/ditto-subnet/pull/3021),
  [`3a5bdc9`](https://github.com/ditto-assistant/ditto-subnet/commit/3a5bdc9a322f9a59b0d694c57d7df4c286e84bfc))


## v0.376.0 (2026-10-20)

### Bug Fixes

- **platform**: Deliver public dashboard data across slow reads
  ([#2752](https://github.com/ditto-assistant/ditto-subnet/pull/2752),
  [`06d0ffc`](https://github.com/ditto-assistant/ditto-subnet/commit/06d0ffcd2de38caf2f95b54cda192017dc1cf0cb))

- **platform**: Keep a validator nonce until its signed request expires
  ([#2925](https://github.com/ditto-assistant/ditto-subnet/pull/2925),
  [`c8bb1d9`](https://github.com/ditto-assistant/ditto-subnet/commit/c8bb1d9ba37463a26a407ccee680679ce082b0c7))

- **screener**: Detect sibling draft fallback and record dedupe
  ([#3016](https://github.com/ditto-assistant/ditto-subnet/pull/3016),
  [`049d8ac`](https://github.com/ditto-assistant/ditto-subnet/commit/049d8ac5ab7998ee15843d37292942a036e1039f))

### Documentation

- **skills**: File screener and Ditto core tickets on every board sweep
  ([#3018](https://github.com/ditto-assistant/ditto-subnet/pull/3018),
  [`a8a4ca1`](https://github.com/ditto-assistant/ditto-subnet/commit/a8a4ca1c80ccd2e9e08779eda201faf1050b731c))

- **validator**: Stop recommending a shared W&B key
  ([#2666](https://github.com/ditto-assistant/ditto-subnet/pull/2666),
  [`cd83f34`](https://github.com/ditto-assistant/ditto-subnet/commit/cd83f340db481b939e4037ae17f00cfbb943f8ab))

### Features

- **platform**: Add contributor identity and build bounties
  ([#2952](https://github.com/ditto-assistant/ditto-subnet/pull/2952),
  [`b2d7cf9`](https://github.com/ditto-assistant/ditto-subnet/commit/b2d7cf9d102281dab240e9aee2e002092041f52d))

- **platform**: Record artifact language inventory in fingerprint provenance
  ([#2838](https://github.com/ditto-assistant/ditto-subnet/pull/2838),
  [`d9e09a4`](https://github.com/ditto-assistant/ditto-subnet/commit/d9e09a4169212624b62ffbf1d9d0c17f4c8b7c75))

- **protocol**: Add report-only private statistical analysis
  ([#2202](https://github.com/ditto-assistant/ditto-subnet/pull/2202),
  [`dbe1122`](https://github.com/ditto-assistant/ditto-subnet/commit/dbe1122b607a5ac3a560d51fefe817bc35bf2a5a))


## v0.375.1 (2026-10-19)

### Bug Fixes

- **screener**: Prevent decoy padding from hiding review leads
  ([#3017](https://github.com/ditto-assistant/ditto-subnet/pull/3017),
  [`6f35997`](https://github.com/ditto-assistant/ditto-subnet/commit/6f35997ba61ec7eaefdd0527262264d592feb090))


## v0.375.0 (2026-10-19)

### Bug Fixes

- **platform**: Carry the public crown incumbent through its owner family
  ([#2849](https://github.com/ditto-assistant/ditto-subnet/pull/2849),
  [`c99aa1d`](https://github.com/ditto-assistant/ditto-subnet/commit/c99aa1dfb3a544ef68e5292bbd130d1b00a72f09))

### Chores

- **infra**: Authorize Peyton cmux SSH key
  ([#3013](https://github.com/ditto-assistant/ditto-subnet/pull/3013),
  [`d1cad84`](https://github.com/ditto-assistant/ditto-subnet/commit/d1cad844bc64d86c08bb76713e5bf0ff68e59809))

### Documentation

- **starter-kit**: Explain v13 same-turn corrections and claim-span normalisation
  ([#2836](https://github.com/ditto-assistant/ditto-subnet/pull/2836),
  [`f69cee8`](https://github.com/ditto-assistant/ditto-subnet/commit/f69cee8628a8a3224243b248ccefd41d4185c104))

### Features

- **infra**: Provision read-only screener logs access
  ([#3014](https://github.com/ditto-assistant/ditto-subnet/pull/3014),
  [`9783371`](https://github.com/ditto-assistant/ditto-subnet/commit/97833716902ea19f933a71dc7ad6fdd2769401e5))

- **platform**: Record per-axis outlier evidence for ATH escalation
  ([#2835](https://github.com/ditto-assistant/ditto-subnet/pull/2835),
  [`b3b9fcd`](https://github.com/ditto-assistant/ditto-subnet/commit/b3b9fcd4f07bd78345a39ad580d491ec3709db56))


## v0.374.1 (2026-10-18)

### Performance Improvements

- **platform**: Bound payout resolution per catch-up sweep
  ([#3012](https://github.com/ditto-assistant/ditto-subnet/pull/3012),
  [`b198707`](https://github.com/ditto-assistant/ditto-subnet/commit/b198707de8c1f1a1153f26a043c23bcf0d5a95c9))


## v0.374.0 (2026-10-18)

### Features

- **platform**: Plan catch-up by reveals and read planned blocks concurrently
  ([#3011](https://github.com/ditto-assistant/ditto-subnet/pull/3011),
  [`99c0d2e`](https://github.com/ditto-assistant/ditto-subnet/commit/99c0d2e62176ce045dc090865a891a85330d2d3b))


## v0.373.1 (2026-10-18)

### Bug Fixes

- **platform**: Read epoch consensus under the runtime that wrote the state
  ([#3008](https://github.com/ditto-assistant/ditto-subnet/pull/3008),
  [`430a634`](https://github.com/ditto-assistant/ditto-subnet/commit/430a634edca57b6a9c67a02b8465b7d697bd02e5))


## v0.373.0 (2026-10-18)

### Features

- **screening**: Enforce per-file source limits with a vendored upstream allowlist
  ([#3002](https://github.com/ditto-assistant/ditto-subnet/pull/3002),
  [`b4d0cf7`](https://github.com/ditto-assistant/ditto-subnet/commit/b4d0cf76562df6c34dc9a7f219aeb5d3876cccce))


## v0.372.3 (2026-10-18)

### Bug Fixes

- **platform**: Keep sparse catch-up across a UID re-registration
  ([#3006](https://github.com/ditto-assistant/ditto-subnet/pull/3006),
  [`01caef4`](https://github.com/ditto-assistant/ditto-subnet/commit/01caef42f3456f1b19be8c173fbaff7198d822d2))


## v0.372.2 (2026-10-18)

### Bug Fixes

- **platform**: Stop payout resolution before the sweep budget expires
  ([#3005](https://github.com/ditto-assistant/ditto-subnet/pull/3005),
  [`1ea4d25`](https://github.com/ditto-assistant/ditto-subnet/commit/1ea4d258ce4c8694c28bdf6d989970f5d61745db))


## v0.372.1 (2026-10-18)

### Bug Fixes

- **platform**: Give the reveal-plan shadow its own window after each sweep
  ([#3004](https://github.com/ditto-assistant/ditto-subnet/pull/3004),
  [`73cc093`](https://github.com/ditto-assistant/ditto-subnet/commit/73cc0930c59e477b4ae9080298fe17f2ccdccb14))


## v0.372.0 (2026-10-18)

### Features

- **platform**: Shadow a reveal-anchored range planner for source-emission catch-up
  ([#3003](https://github.com/ditto-assistant/ditto-subnet/pull/3003),
  [`af0c55d`](https://github.com/ditto-assistant/ditto-subnet/commit/af0c55d0e2f174aab3b61241e8c37529d6c4389b))


## v0.371.2 (2026-10-18)

### Bug Fixes

- **screener**: Report an L3 safe claim on a truncated dossier as inconclusive
  ([#2999](https://github.com/ditto-assistant/ditto-subnet/pull/2999),
  [`29a8f4d`](https://github.com/ditto-assistant/ditto-subnet/commit/29a8f4d5d2f595a4f469b3c2557bb8db1e66de78))


## v0.371.1 (2026-10-18)

### Bug Fixes

- **platform**: Unstick source-emission decoding and fingerprint upgrade blocks on their own runtime
  ([#3000](https://github.com/ditto-assistant/ditto-subnet/pull/3000),
  [`abc2ab0`](https://github.com/ditto-assistant/ditto-subnet/commit/abc2ab06990d9b20e968e1a6ceaf3ef9758ebc19))


## v0.371.0 (2026-10-18)

### Bug Fixes

- **platform**: Admit runtime upgrades by consumed interface, not WASM hash
  ([#2993](https://github.com/ditto-assistant/ditto-subnet/pull/2993),
  [`7a3c66f`](https://github.com/ditto-assistant/ditto-subnet/commit/7a3c66ffe82f3f684a5b6f3005aad2dbdb000763))

### Features

- **platform**: Read treasury receipts across runtime upgrades and report what moved
  ([#2994](https://github.com/ditto-assistant/ditto-subnet/pull/2994),
  [`c96c33e`](https://github.com/ditto-assistant/ditto-subnet/commit/c96c33e6b83f426fc167d0fd05a9d395ba1de246))


## v0.370.0 (2026-10-17)

### Features

- **validator,platform**: Announce host specs in heartbeat protocol v32
  ([#2996](https://github.com/ditto-assistant/ditto-subnet/pull/2996),
  [`3f27995`](https://github.com/ditto-assistant/ditto-subnet/commit/3f279959080d40682a95e1b6faac12eaeac4780a))


## v0.369.4 (2026-10-17)

### Bug Fixes

- **platform**: Rebind block-less v13 dataset pins at lease time
  ([#2992](https://github.com/ditto-assistant/ditto-subnet/pull/2992),
  [`adff43a`](https://github.com/ditto-assistant/ditto-subnet/commit/adff43a6c31ca13388ba93bd996531a03f407d46))


## v0.369.3 (2026-10-15)

### Bug Fixes

- **validator**: Name a missed /seed deadline instead of an anonymous scoring_error
  ([#2922](https://github.com/ditto-assistant/ditto-subnet/pull/2922),
  [`b9f9805`](https://github.com/ditto-assistant/ditto-subnet/commit/b9f98052aae6aaf071907d21e0dc1bf15775a3c4))


## v0.369.2 (2026-10-15)

### Bug Fixes

- **validator**: Cancel continual retests when their lease is revoked
  ([#2905](https://github.com/ditto-assistant/ditto-subnet/pull/2905),
  [`7c4fa4a`](https://github.com/ditto-assistant/ditto-subnet/commit/7c4fa4a5d41fe1a57335eea3926812d9c4e0ccec))

### Chores

- **skills**: Add rolling top-5 board sweep workflow
  ([#2924](https://github.com/ditto-assistant/ditto-subnet/pull/2924),
  [`37e6f78`](https://github.com/ditto-assistant/ditto-subnet/commit/37e6f780e2388bd993d1d1907eb9548e71764558))


## v0.369.1 (2026-10-15)

### Bug Fixes

- **platform**: Admit audited Subtensor v475-v478 source receipts under Yuma
  ([#2941](https://github.com/ditto-assistant/ditto-subnet/pull/2941),
  [`85ac8fa`](https://github.com/ditto-assistant/ditto-subnet/commit/85ac8fac165191f089ec0ccaff0235adabe4d9fe))


## v0.369.0 (2026-10-15)

### Features

- **platform**: Release banned kings' source under the same gate
  ([#2938](https://github.com/ditto-assistant/ditto-subnet/pull/2938),
  [`f2fb697`](https://github.com/ditto-assistant/ditto-subnet/commit/f2fb697eec716a29c0b74dc75306b3489fe16ccf))

- **platform**: Replay the source-emission backlog sparsely
  ([#2940](https://github.com/ditto-assistant/ditto-subnet/pull/2940),
  [`9783aba`](https://github.com/ditto-assistant/ditto-subnet/commit/9783aba1a0b941a67a33a5f228198404aeb169ab))


## v0.368.1 (2026-10-15)

### Bug Fixes

- **backroom**: Accept the fail-once zero infra-grant cap on reinstatements
  ([#2937](https://github.com/ditto-assistant/ditto-subnet/pull/2937),
  [`dbc7ad2`](https://github.com/ditto-assistant/ditto-subnet/commit/dbc7ad23729a637a6b12e681c49299e1bd41ec45))


## v0.368.0 (2026-10-15)

### Features

- **platform,backroom**: Record a board-review clear without holding the agent
  ([#2932](https://github.com/ditto-assistant/ditto-subnet/pull/2932),
  [`2f8e476`](https://github.com/ditto-assistant/ditto-subnet/commit/2f8e4765c1107cd9eecd317baeac5e311999246f))


## v0.367.0 (2026-10-15)

### Features

- **platform**: Widen the v13 scorer cohort to 3-16 validators and count only issuable validators
  toward owner quorum ([#2908](https://github.com/ditto-assistant/ditto-subnet/pull/2908),
  [`eb08e70`](https://github.com/ditto-assistant/ditto-subnet/commit/eb08e70e621b80ab25fa9b8e04f13631b1a7283d))


## v0.366.1 (2026-10-15)

### Bug Fixes

- **platform**: Require payout ambiguity to reproduce and rescan discarded payouts
  ([#2935](https://github.com/ditto-assistant/ditto-subnet/pull/2935),
  [`d7bcc8e`](https://github.com/ditto-assistant/ditto-subnet/commit/d7bcc8e50963d44b965e9dc50f6247a27ae69200))


## v0.366.0 (2026-10-14)

### Bug Fixes

- **platform**: Report live Gamma routing on the public treasury page
  ([#2916](https://github.com/ditto-assistant/ditto-subnet/pull/2916),
  [`79a5ccb`](https://github.com/ditto-assistant/ditto-subnet/commit/79a5ccb3d73bcf0062ed5afdbf77a7d04797aed6))

### Features

- **skills**: Add a miner-facing subnet-status skill
  ([#2914](https://github.com/ditto-assistant/ditto-subnet/pull/2914),
  [`ccc78d0`](https://github.com/ditto-assistant/ditto-subnet/commit/ccc78d0b16f415137ee3f756b628796f84ec61d0))


## v0.365.0 (2026-10-14)

### Features

- **treasury**: Support cold-approved manual transfers up to 2500 alpha
  ([#2923](https://github.com/ditto-assistant/ditto-subnet/pull/2923),
  [`a408ab3`](https://github.com/ditto-assistant/ditto-subnet/commit/a408ab3acabe7f532b9bfe684567f6e04f8d35d4))


## v0.364.0 (2026-10-14)

### Features

- **validator,platform**: Make the KOTH payout curve an operator setting
  ([#2913](https://github.com/ditto-assistant/ditto-subnet/pull/2913),
  [`6c2c0f7`](https://github.com/ditto-assistant/ditto-subnet/commit/6c2c0f7f2906558cc96ab797ec04884231509820))


## v0.363.0 (2026-10-14)

### Bug Fixes

- **treasury**: Refresh manual readiness during receipt catch-up
  ([#2920](https://github.com/ditto-assistant/ditto-subnet/pull/2920),
  [`b989fea`](https://github.com/ditto-assistant/ditto-subnet/commit/b989fea368ec3ca8d7e97cabfce89c3e42cfa4af))

### Features

- **platform,backroom**: Record a per-epoch Gamma ledger from chain state
  ([#2917](https://github.com/ditto-assistant/ditto-subnet/pull/2917),
  [`cc184ec`](https://github.com/ditto-assistant/ditto-subnet/commit/cc184ec9fbd9e79ee72848f6e13081881a928eec))


## v0.362.2 (2026-10-14)

### Bug Fixes

- **infra**: Provision the Finney archive credential container
  ([#2915](https://github.com/ditto-assistant/ditto-subnet/pull/2915),
  [`90cff09`](https://github.com/ditto-assistant/ditto-subnet/commit/90cff09f301a5dc3df716e73205e33d1cf6c1c77))

- **platform**: Cap request bodies before they are spooled
  ([#2771](https://github.com/ditto-assistant/ditto-subnet/pull/2771),
  [`62a7692`](https://github.com/ditto-assistant/ditto-subnet/commit/62a76927a4c242a081d4d4d1e91e7deca19fe640))

- **treasury**: Accept complete signed WAL-mode backups
  ([#2919](https://github.com/ditto-assistant/ditto-subnet/pull/2919),
  [`45f5e83`](https://github.com/ditto-assistant/ditto-subnet/commit/45f5e83471538009f2adfbf127cba6bd9339b018))

- **treasury**: Recover custody across audited Finney runtimes
  ([#2918](https://github.com/ditto-assistant/ditto-subnet/pull/2918),
  [`d278823`](https://github.com/ditto-assistant/ditto-subnet/commit/d2788232ffbe37af05f0279b55c2a8d6dc13837d))


## v0.362.1 (2026-10-14)

### Bug Fixes

- **screener**: Name the provider's fault code on a parked L2/L3 review
  ([#2907](https://github.com/ditto-assistant/ditto-subnet/pull/2907),
  [`ca5ec54`](https://github.com/ditto-assistant/ditto-subnet/commit/ca5ec54246a0bd0265291bbe731d5dcca3167b1d))


## v0.362.0 (2026-10-13)

### Features

- **platform**: Accept ATH rejects on agents still below scoring quorum
  ([#2906](https://github.com/ditto-assistant/ditto-subnet/pull/2906),
  [`92e3dcf`](https://github.com/ditto-assistant/ditto-subnet/commit/92e3dcfb460c566ae5c66a26cfbffb18bd1f3fab))


## v0.361.0 (2026-10-13)

### Bug Fixes

- **relay**: Match chat RPM env fallbacks to the board defaults
  ([#2854](https://github.com/ditto-assistant/ditto-subnet/pull/2854),
  [`cec8c70`](https://github.com/ditto-assistant/ditto-subnet/commit/cec8c70dd69bb5f1fdd06aa31ef589f01da81e64))

### Features

- **platform**: Report the configured source archive provider
  ([#2870](https://github.com/ditto-assistant/ditto-subnet/pull/2870),
  [`d9b0ae8`](https://github.com/ditto-assistant/ditto-subnet/commit/d9b0ae81f0e1076e21e89036e8a198bd7927f063))


## v0.360.1 (2026-10-13)

### Bug Fixes

- **tests**: Widen the treasury activation reader timing window
  ([#2891](https://github.com/ditto-assistant/ditto-subnet/pull/2891),
  [`168dfe3`](https://github.com/ditto-assistant/ditto-subnet/commit/168dfe30cea59d16cf4d9c66f0c4fac839df973c))

### Chores

- **security**: Digest-pin remaining image bases and deployed sidecars
  ([#2831](https://github.com/ditto-assistant/ditto-subnet/pull/2831),
  [`d9eb7b8`](https://github.com/ditto-assistant/ditto-subnet/commit/d9eb7b87b85f64fce90e95b783fb2271c798b0ac))


## v0.360.0 (2026-10-13)

### Features

- **platform**: Add owner downloads and submission versions
  ([#2868](https://github.com/ditto-assistant/ditto-subnet/pull/2868),
  [`bfb6368`](https://github.com/ditto-assistant/ditto-subnet/commit/bfb63688381b5b49e913b196151d2a52936c6e29))


## v0.359.0 (2026-10-13)

### Bug Fixes

- **dittobench**: Let operators enforce control-plane auth and reject the public broker token
  ([#2830](https://github.com/ditto-assistant/ditto-subnet/pull/2830),
  [`f773f8b`](https://github.com/ditto-assistant/ditto-subnet/commit/f773f8b54cea61c24b0e6c1df4208bdcdc3ff919))

- **platform**: Bound request bodies before authentication
  ([#2826](https://github.com/ditto-assistant/ditto-subnet/pull/2826),
  [`103f95f`](https://github.com/ditto-assistant/ditto-subnet/commit/103f95f0c7f3ae4458a7a98f85a9ebe4054bf330))

- **platform**: Record review events for policy-only rescreen passes
  ([#2829](https://github.com/ditto-assistant/ditto-subnet/pull/2829),
  [`15fed9e`](https://github.com/ditto-assistant/ditto-subnet/commit/15fed9ed63d7af3460c247280bd71c343a8f7f30))

### Features

- **platform**: Diff source between any two agents for lineage review
  ([#2834](https://github.com/ditto-assistant/ditto-subnet/pull/2834),
  [`6aa22da`](https://github.com/ditto-assistant/ditto-subnet/commit/6aa22da9905f48cfa710f2d2d262620f5c26fc46))

- **platform**: Report ATH and copy-review queue age against SLO
  ([#2833](https://github.com/ditto-assistant/ditto-subnet/pull/2833),
  [`8acc729`](https://github.com/ditto-assistant/ditto-subnet/commit/8acc729f12c749defebb68663afecae01f4cf4c1))

- **scoring**: Publish every composite gate factor
  ([#2832](https://github.com/ditto-assistant/ditto-subnet/pull/2832),
  [`cca2486`](https://github.com/ditto-assistant/ditto-subnet/commit/cca248617969d977664902e2278e6ac2a0d41400))

### Testing

- **datagen**: Add a generator pool cardinality canary
  ([#2840](https://github.com/ditto-assistant/ditto-subnet/pull/2840),
  [`d6c901f`](https://github.com/ditto-assistant/ditto-subnet/commit/d6c901f2ab6af4c4f9994afc879dd689e1e1cbc3))


## v0.358.2 (2026-10-13)

### Bug Fixes

- **backroom**: Publish the quarantine batch execute input schema
  ([#2865](https://github.com/ditto-assistant/ditto-subnet/pull/2865),
  [`7ffb648`](https://github.com/ditto-assistant/ditto-subnet/commit/7ffb64851bb0cf903c66889c92cd293606da6214))


## v0.358.1 (2026-10-13)

### Bug Fixes

- **dittobench**: Stop charging stale request timestamps to the agent
  ([#2866](https://github.com/ditto-assistant/ditto-subnet/pull/2866),
  [`8875f2c`](https://github.com/ditto-assistant/ditto-subnet/commit/8875f2ce76655b33d26e674ef2cf28a94b077bb6))


## v0.358.0 (2026-10-13)

### Documentation

- **backroom-review**: Correct clear-v42 precedent for the v13 claim grader
  ([#2859](https://github.com/ditto-assistant/ditto-subnet/pull/2859),
  [`4e5bbf8`](https://github.com/ditto-assistant/ditto-subnet/commit/4e5bbf8167bcea4bb25eb23644cb253e3547cf35))

### Features

- **treasury**: Let the coldkey sign a Gamma range adjustable from Backroom
  ([#2861](https://github.com/ditto-assistant/ditto-subnet/pull/2861),
  [`7431ce9`](https://github.com/ditto-assistant/ditto-subnet/commit/7431ce9cee9f21752491c06434e0ac133cfc0504))


## v0.357.2 (2026-10-13)

### Bug Fixes

- **miner-cli**: Let ditto practice reject options it cannot honour
  ([#2640](https://github.com/ditto-assistant/ditto-subnet/pull/2640),
  [`f736eed`](https://github.com/ditto-assistant/ditto-subnet/commit/f736eed0e1b8c42161ec85420159a0d97623d06e))

- **relay**: Apply Backroom requests-per-minute limits at admission
  ([#2625](https://github.com/ditto-assistant/ditto-subnet/pull/2625),
  [`1ec030e`](https://github.com/ditto-assistant/ditto-subnet/commit/1ec030eb031dbec01e39272e79b752877dad9563))


## v0.357.1 (2026-10-13)

### Bug Fixes

- **platform**: Let the source-emission collector outpace the chain
  ([#2852](https://github.com/ditto-assistant/ditto-subnet/pull/2852),
  [`1a7bb89`](https://github.com/ditto-assistant/ditto-subnet/commit/1a7bb89ad0eaf6cf5e00c3b082d67e143c661f26))


## v0.357.0 (2026-10-10)

### Chores

- **infra**: Prepare recovered coding host retirement
  ([#2841](https://github.com/ditto-assistant/ditto-subnet/pull/2841),
  [`b9ffad6`](https://github.com/ditto-assistant/ditto-subnet/commit/b9ffad6fbe51d0f4e9e7e91468927df6b1856301))

- **infra**: Retire recovered native coding host
  ([#2842](https://github.com/ditto-assistant/ditto-subnet/pull/2842),
  [`447f33c`](https://github.com/ditto-assistant/ditto-subnet/commit/447f33c4d2a8726dbf857b6c5066bca600cace11))

### Features

- **gamma**: Allow service allocations up to 100 percent
  ([#2845](https://github.com/ditto-assistant/ditto-subnet/pull/2845),
  [`fe22d27`](https://github.com/ditto-assistant/ditto-subnet/commit/fe22d27fe55983414d6092ed30f941cb29f41924))


## v0.356.17 (2026-10-09)

### Bug Fixes

- **chain**: Skip metadata startup for header-only RPC reads
  ([#2822](https://github.com/ditto-assistant/ditto-subnet/pull/2822),
  [`dbc3296`](https://github.com/ditto-assistant/ditto-subnet/commit/dbc32964452a701b5554f8fc912234ca6f0e9e45))

- **ledger**: Project confirmation fold fields beside score audit JSON
  ([#2824](https://github.com/ditto-assistant/ditto-subnet/pull/2824),
  [`696611a`](https://github.com/ditto-assistant/ditto-subnet/commit/696611a873ae856ed1f8275f7ac6c957b294f30b))

- **validator**: Report safe receipt failure coordinates
  ([#2820](https://github.com/ditto-assistant/ditto-subnet/pull/2820),
  [`e97d132`](https://github.com/ditto-assistant/ditto-subnet/commit/e97d132cd4bb43dd0a6e42ab7ee1786f524f4498))

### Chores

- **tests**: Retain SIGTERM drain failure diagnostics
  ([#2825](https://github.com/ditto-assistant/ditto-subnet/pull/2825),
  [`f787190`](https://github.com/ditto-assistant/ditto-subnet/commit/f787190581ec33bb76f3ff9ddd1f74e15dc4143b))


## v0.356.16 (2026-10-09)

### Bug Fixes

- **observability**: Accept signed v3 receipt failure context
  ([#2819](https://github.com/ditto-assistant/ditto-subnet/pull/2819),
  [`a86cdb3`](https://github.com/ditto-assistant/ditto-subnet/commit/a86cdb33b1abfb2bf5514c145ae25de809330f48))


## v0.356.15 (2026-10-09)

### Bug Fixes

- **platform**: Populate validator weight pin and fold provenance
  ([#2800](https://github.com/ditto-assistant/ditto-subnet/pull/2800),
  [`8116201`](https://github.com/ditto-assistant/ditto-subnet/commit/81162014349f6189f1c1b27a8c8696aac1fb9bab))

- **receipts**: Allow signed-policy followers to forward evidence
  ([#2817](https://github.com/ditto-assistant/ditto-subnet/pull/2817),
  [`f73696d`](https://github.com/ditto-assistant/ditto-subnet/commit/f73696d14c2424bc2d4f65764b896a650f7db711))


## v0.356.14 (2026-10-09)

### Bug Fixes

- **infra**: Preserve production collation in backup recovery
  ([#2816](https://github.com/ditto-assistant/ditto-subnet/pull/2816),
  [`e2c20a2`](https://github.com/ditto-assistant/ditto-subnet/commit/e2c20a282a79cfb9810f4ec07cd4012525b4c9ad))

- **platform**: Bound overlapping conversation admission polls
  ([#2810](https://github.com/ditto-assistant/ditto-subnet/pull/2810),
  [`e4c4ec8`](https://github.com/ditto-assistant/ditto-subnet/commit/e4c4ec8c59b46eacde3389d623a3152abb7b1ce6))

### Performance Improvements

- **platform**: Persist score stderr without audit blob reads
  ([#2812](https://github.com/ditto-assistant/ditto-subnet/pull/2812),
  [`b391257`](https://github.com/ditto-assistant/ditto-subnet/commit/b391257f1783a99fa113d05b562036735f4df81c))


## v0.356.13 (2026-10-09)

### Bug Fixes

- **infra**: Diagnose restore SQLSTATE without private messages
  ([#2808](https://github.com/ditto-assistant/ditto-subnet/pull/2808),
  [`4d08a9f`](https://github.com/ditto-assistant/ditto-subnet/commit/4d08a9fcc985a93541c974d73decb5f7c90a22d9))

- **infra**: Identify restore CHECK failures without row details
  ([#2811](https://github.com/ditto-assistant/ditto-subnet/pull/2811),
  [`4ea90ea`](https://github.com/ditto-assistant/ditto-subnet/commit/4ea90ea03e24b3d0d0750f75d172fd9761c32bfd))

- **validator**: Report bounded receipt validation diagnostics
  ([#2803](https://github.com/ditto-assistant/ditto-subnet/pull/2803),
  [`9aeb1d2`](https://github.com/ditto-assistant/ditto-subnet/commit/9aeb1d2b053e875d8027da2388d3a0e2d3b3a5bc))


## v0.356.12 (2026-10-09)

### Bug Fixes

- **infra**: Report safe PostgreSQL restore failure stages
  ([#2807](https://github.com/ditto-assistant/ditto-subnet/pull/2807),
  [`4c82b92`](https://github.com/ditto-assistant/ditto-subnet/commit/4c82b92f81fb2a50d2815bc60fac5969d9ce9be5))

- **protocol**: Expose signed receipt validation diagnostics
  ([#2802](https://github.com/ditto-assistant/ditto-subnet/pull/2802),
  [`0b666c5`](https://github.com/ditto-assistant/ditto-subnet/commit/0b666c52d863ffb594fdbf8b317ec0131ff55a8e))


## v0.356.11 (2026-10-09)

### Performance Improvements

- **platform**: Skip public display work for finalized admission
  ([#2806](https://github.com/ditto-assistant/ditto-subnet/pull/2806),
  [`1b94024`](https://github.com/ditto-assistant/ditto-subnet/commit/1b940248bfc9619e089fafc8fc0cf8f3afb43caa))


## v0.356.10 (2026-10-09)

### Bug Fixes

- **infra**: Qualify and enable production PostgreSQL backups
  ([#2798](https://github.com/ditto-assistant/ditto-subnet/pull/2798),
  [`5d0e39d`](https://github.com/ditto-assistant/ditto-subnet/commit/5d0e39d630c92dd37e2e6fe9f618da001ea8fb3d))


## v0.356.9 (2026-10-09)

### Bug Fixes

- **validator**: Expose safe receipt validation diagnostics
  ([#2797](https://github.com/ditto-assistant/ditto-subnet/pull/2797),
  [`963fe24`](https://github.com/ditto-assistant/ditto-subnet/commit/963fe241a130d29a1b2327e4cec4281ab9b3f3a7))


## v0.356.8 (2026-10-09)

### Performance Improvements

- **platform**: Bound confirmation median proof hydration
  ([#2794](https://github.com/ditto-assistant/ditto-subnet/pull/2794),
  [`2ebf13a`](https://github.com/ditto-assistant/ditto-subnet/commit/2ebf13a50e79f1ef8c9d95da4e5a0003b54556f0))


## v0.356.7 (2026-10-09)

### Bug Fixes

- **platform**: Extract partial ledger evidence in one pass
  ([#2792](https://github.com/ditto-assistant/ditto-subnet/pull/2792),
  [`a3b7665`](https://github.com/ditto-assistant/ditto-subnet/commit/a3b76653668b32a60f2a208d776c68c5ac6cc273))


## v0.356.6 (2026-10-09)

### Bug Fixes

- **platform**: Disable JIT for request-serving database connections
  ([#2789](https://github.com/ditto-assistant/ditto-subnet/pull/2789),
  [`bbde01e`](https://github.com/ditto-assistant/ditto-subnet/commit/bbde01e805a51a66eb1a7040201c54c59264edeb))

### Performance Improvements

- **platform**: Reuse decoded treasury runtime metadata
  ([#2788](https://github.com/ditto-assistant/ditto-subnet/pull/2788),
  [`f45493f`](https://github.com/ditto-assistant/ditto-subnet/commit/f45493f1ceb9f3f0b1b3562790ae2beafd9f3c7e))


## v0.356.5 (2026-10-09)

### Bug Fixes

- **platform**: Expose bounded treasury read failures
  ([#2784](https://github.com/ditto-assistant/ditto-subnet/pull/2784),
  [`90212c5`](https://github.com/ditto-assistant/ditto-subnet/commit/90212c59cb28170d81294166e434250155c087c9))

- **platform**: Isolate efficiency materialization transactions
  ([#2787](https://github.com/ditto-assistant/ditto-subnet/pull/2787),
  [`d783e0d`](https://github.com/ditto-assistant/ditto-subnet/commit/d783e0d5d55d71329f4dce37356e8a29622d2426))

### Chores

- **ops**: Allow read-only explain of case expressions
  ([#2783](https://github.com/ditto-assistant/ditto-subnet/pull/2783),
  [`ccd22fa`](https://github.com/ditto-assistant/ditto-subnet/commit/ccd22fa588b236f6e5ba2285b9eb57b406c9f59e))

### Performance Improvements

- **platform**: Extract scalar ledger stderr once per winner
  ([#2786](https://github.com/ditto-assistant/ditto-subnet/pull/2786),
  [`c6fd96b`](https://github.com/ditto-assistant/ditto-subnet/commit/c6fd96b7e52c608553015decb19714cf8cad1609))


## v0.356.4 (2026-10-08)

### Performance Improvements

- **platform**: Extract ledger proof evidence in one pass
  ([#2777](https://github.com/ditto-assistant/ditto-subnet/pull/2777),
  [`81dee19`](https://github.com/ditto-assistant/ditto-subnet/commit/81dee19574dbbbd6751b0872bea4e080bcfe7eb3))


## v0.356.3 (2026-10-08)

### Bug Fixes

- **platform**: Expose epoch pin producer failures
  ([#2776](https://github.com/ditto-assistant/ditto-subnet/pull/2776),
  [`bfb2a76`](https://github.com/ditto-assistant/ditto-subnet/commit/bfb2a76d51797fff530909bc0f8375e6b6794c3a))


## v0.356.2 (2026-10-08)

### Bug Fixes

- **platform**: Validate treasury heartbeats after database reads
  ([#2773](https://github.com/ditto-assistant/ditto-subnet/pull/2773),
  [`baeda00`](https://github.com/ditto-assistant/ditto-subnet/commit/baeda006051d40d196b9f7fdc8017b6cb1949ecf))


## v0.356.1 (2026-10-07)

### Bug Fixes

- **gamma**: Accept known unset mailbox storage defaults
  ([#2765](https://github.com/ditto-assistant/ditto-subnet/pull/2765),
  [`6ed7bf7`](https://github.com/ditto-assistant/ditto-subnet/commit/6ed7bf79b8218c7b1f9f6cd93f5564cdb25367dc))

### Chores

- **gamma**: Enable production manual transfer mailbox
  ([#2766](https://github.com/ditto-assistant/ditto-subnet/pull/2766),
  [`790a88c`](https://github.com/ditto-assistant/ditto-subnet/commit/790a88cbe220b702bba0b246b8b53f484a56fe24))

### Continuous Integration

- Restore GitHub PR checks and retain manual Depot fallback
  ([#2768](https://github.com/ditto-assistant/ditto-subnet/pull/2768),
  [`701d4b9`](https://github.com/ditto-assistant/ditto-subnet/commit/701d4b962b4c2c75a195595b3c2f787d4240e4f2))

### Documentation

- **gamma**: Record restricted Pub/Sub host prerequisite
  ([#2767](https://github.com/ditto-assistant/ditto-subnet/pull/2767),
  [`2ae674c`](https://github.com/ditto-assistant/ditto-subnet/commit/2ae674c76d3fc81d62da4f8b89c09028c51ece87))


## v0.356.0 (2026-10-07)

### Features

- **treasury**: Finish Backroom manual transfer button and automatic receipts
  ([#2755](https://github.com/ditto-assistant/ditto-subnet/pull/2755),
  [`ff288c5`](https://github.com/ditto-assistant/ditto-subnet/commit/ff288c5652b2245bc45641959409e440ba2b3ce1))


## v0.355.5 (2026-10-06)

### Bug Fixes

- **dashboard**: Serve direct gamma page requests
  ([#2763](https://github.com/ditto-assistant/ditto-subnet/pull/2763),
  [`77a78fe`](https://github.com/ditto-assistant/ditto-subnet/commit/77a78fe5ab4e2e978e21d661b7a81795924a903f))


## v0.355.4 (2026-10-06)

### Performance Improvements

- **platform**: Correlate screening aggregates per agent and bound remaining details reads
  ([#2761](https://github.com/ditto-assistant/ditto-subnet/pull/2761),
  [`43d3315`](https://github.com/ditto-assistant/ditto-subnet/commit/43d3315420c9f86d6d186e71a9cba1729ea36d0e))


## v0.355.3 (2026-10-06)

### Bug Fixes

- **dashboard**: Link gamma receipts to Taostats transactions
  ([`4944ed3`](https://github.com/ditto-assistant/ditto-subnet/commit/4944ed374333fe1b744a5313fb0b300b5e4c7b60))


## v0.355.2 (2026-10-06)

### Bug Fixes

- **platform**: Recover invalid audit index during migration retries
  ([#2758](https://github.com/ditto-assistant/ditto-subnet/pull/2758),
  [`8291c4d`](https://github.com/ditto-assistant/ditto-subnet/commit/8291c4d05f87890e7b96759d92cac0c5a07da953))

- **treasury**: Let all validators follow the signed gamma ledger
  ([#2757](https://github.com/ditto-assistant/ditto-subnet/pull/2757),
  [`b15c03d`](https://github.com/ditto-assistant/ditto-subnet/commit/b15c03d6832a769723d042e595da670dcc8901da))


## v0.355.1 (2026-10-06)

### Bug Fixes

- **platform**: Collapse owner families after the registration filter
  ([#2701](https://github.com/ditto-assistant/ditto-subnet/pull/2701),
  [`fd17b78`](https://github.com/ditto-assistant/ditto-subnet/commit/fd17b7856354f7bd21da9cd043119c20745581e7))

- **validator**: Stop polling the ledger while waiting for the weight window
  ([#2754](https://github.com/ditto-assistant/ditto-subnet/pull/2754),
  [`2123eac`](https://github.com/ditto-assistant/ditto-subnet/commit/2123eac1db04845ffc1af4f4d9b00bea0e428ec1))

### Chores

- **skills**: Add contributor PR review workflow
  ([#2756](https://github.com/ditto-assistant/ditto-subnet/pull/2756),
  [`4bb23de`](https://github.com/ditto-assistant/ditto-subnet/commit/4bb23de1f035233f28cdea3a70228938ad755703))


## v0.355.0 (2026-10-06)

### Features

- **treasury**: Prepare bounded manual collector transfers
  ([#2748](https://github.com/ditto-assistant/ditto-subnet/pull/2748),
  [`7dd1e30`](https://github.com/ditto-assistant/ditto-subnet/commit/7dd1e300d64f16299c82733ec5e3d710989d8302))

### Performance Improvements

- **platform**: Bound screening claim, ledger and quorum telemetry database costs
  ([#2744](https://github.com/ditto-assistant/ditto-subnet/pull/2744),
  [`727749f`](https://github.com/ditto-assistant/ditto-subnet/commit/727749f71ece2434357bbada7898e67cdc7b0787))


## v0.354.0 (2026-10-06)

### Bug Fixes

- **treasury**: Expose read-only finalized receipt preflight
  ([#2745](https://github.com/ditto-assistant/ditto-subnet/pull/2745),
  [`eed684f`](https://github.com/ditto-assistant/ditto-subnet/commit/eed684f36d000b30ea17743293abcb8adb21babd))

### Features

- **gamma**: Show verified public wallet transaction trail
  ([#2746](https://github.com/ditto-assistant/ditto-subnet/pull/2746),
  [`6fea0ac`](https://github.com/ditto-assistant/ditto-subnet/commit/6fea0ac0a97dd9c8e78ab6951158675da4c1dc46))


## v0.353.14 (2026-10-06)

### Bug Fixes

- Finish bounded Gamma receipt audit through Backroom
  ([#2743](https://github.com/ditto-assistant/ditto-subnet/pull/2743),
  [`2760e41`](https://github.com/ditto-assistant/ditto-subnet/commit/2760e4188347a83b8198087ec8c23489f7bf4776))

- Preflight minimum stake and replace failed collector canary
  ([#2739](https://github.com/ditto-assistant/ditto-subnet/pull/2739),
  [`2a0c96d`](https://github.com/ditto-assistant/ditto-subnet/commit/2a0c96d28830666f380962486d1acbd5027b84d3))


## v0.353.13 (2026-10-06)

### Bug Fixes

- **platform**: Resolve pending payouts when the catch-up scan fails
  ([#2738](https://github.com/ditto-assistant/ditto-subnet/pull/2738),
  [`302abb3`](https://github.com/ditto-assistant/ditto-subnet/commit/302abb3951a02fe84e8bec5f144e3075681f8bd8))


## v0.353.12 (2026-10-06)

### Bug Fixes

- **collector**: Separate archive scans from transfer signing
  ([#2736](https://github.com/ditto-assistant/ditto-subnet/pull/2736),
  [`8aba3f4`](https://github.com/ditto-assistant/ditto-subnet/commit/8aba3f4ea8a7cd504a161f27cdb51b675ee63b56))

- **platform**: Separate receipt policy and settings revisions
  ([#2735](https://github.com/ditto-assistant/ditto-subnet/pull/2735),
  [`2453d55`](https://github.com/ditto-assistant/ditto-subnet/commit/2453d551e4e79018363aa6d280a4dc0417d63cd2))

- **validator**: Skip the owner hotkey read when the vector has no burn residual
  ([#2708](https://github.com/ditto-assistant/ditto-subnet/pull/2708),
  [`ba058e3`](https://github.com/ditto-assistant/ditto-subnet/commit/ba058e374e8f0a67d7b79f352d25682d8fcd0c32))


## v0.353.11 (2026-10-06)

### Bug Fixes

- **platform**: Widen source-emission catch-up sweeps
  ([#2732](https://github.com/ditto-assistant/ditto-subnet/pull/2732),
  [`f3754a2`](https://github.com/ditto-assistant/ditto-subnet/commit/f3754a2dc77aa66541a7e23e187049193e6e7e02))


## v0.353.10 (2026-10-06)

### Bug Fixes

- **platform**: Bind epoch schedule to finalized startup
  ([`c3d509b`](https://github.com/ditto-assistant/ditto-subnet/commit/c3d509b4d1ad007f5e2921df29ff533587a11681))

### Chores

- **tests**: Isolate scoring readiness policy snapshot
  ([`d132f49`](https://github.com/ditto-assistant/ditto-subnet/commit/d132f4994da3f36f32a145408c700879180257d4))


## v0.353.9 (2026-10-06)

### Bug Fixes

- **gamma**: Adapt pylon finalized RPC wire shapes
  ([#2731](https://github.com/ditto-assistant/ditto-subnet/pull/2731),
  [`7d64c0e`](https://github.com/ditto-assistant/ditto-subnet/commit/7d64c0e18e35603f299bb4176aadb87215d796eb))


## v0.353.8 (2026-10-06)

### Bug Fixes

- **platform**: Expose gamma ledger-clock diagnostics
  ([#2730](https://github.com/ditto-assistant/ditto-subnet/pull/2730),
  [`a1aa7e5`](https://github.com/ditto-assistant/ditto-subnet/commit/a1aa7e5e447aa567f06558f11bad78008c093344))

### Documentation

- **gamma**: Explain capped partial canary receipts
  ([#2728](https://github.com/ditto-assistant/ditto-subnet/pull/2728),
  [`76e777b`](https://github.com/ditto-assistant/ditto-subnet/commit/76e777b81d5c5942cb697705a96e4449629ed516))

### Performance Improvements

- **gamma**: Avoid duplicate historical identity reads
  ([#2729](https://github.com/ditto-assistant/ditto-subnet/pull/2729),
  [`344ffde`](https://github.com/ditto-assistant/ditto-subnet/commit/344ffde4e23d7eb5436bee81f65a21f420ba8079))


## v0.353.7 (2026-10-06)

### Bug Fixes

- **treasury**: Conserve capped canary receipt remainders
  ([#2726](https://github.com/ditto-assistant/ditto-subnet/pull/2726),
  [`0a030a0`](https://github.com/ditto-assistant/ditto-subnet/commit/0a030a0fb2ee1c9bb2b9c55437a4516af8973cbd))

- **treasury**: Reuse fresh scoped dispatch reads
  ([#2727](https://github.com/ditto-assistant/ditto-subnet/pull/2727),
  [`d1dc5d3`](https://github.com/ditto-assistant/ditto-subnet/commit/d1dc5d3230032f94430256c1dd5b3e13b41a61f3))


## v0.353.6 (2026-10-06)

### Bug Fixes

- **gamma**: Show recorded runtime separately from verified funds
  ([#2725](https://github.com/ditto-assistant/ditto-subnet/pull/2725),
  [`219ef5e`](https://github.com/ditto-assistant/ditto-subnet/commit/219ef5e98071e9b0c52660f11cb5457a342cce5d))


## v0.353.5 (2026-10-06)

### Bug Fixes

- **treasury**: Scope permission proofs to managed validators
  ([#2724](https://github.com/ditto-assistant/ditto-subnet/pull/2724),
  [`9f8870b`](https://github.com/ditto-assistant/ditto-subnet/commit/9f8870b81435027b0e4499204adbbdf6a104f76f))


## v0.353.4 (2026-10-06)

### Bug Fixes

- **platform**: Initialize treasury reads at their finalized snapshot
  ([#2723](https://github.com/ditto-assistant/ditto-subnet/pull/2723),
  [`ac7d89e`](https://github.com/ditto-assistant/ditto-subnet/commit/ac7d89e8889b4e50d82b699610952643e0279166))


## v0.353.3 (2026-10-06)

### Bug Fixes

- **platform**: Evaluate Gamma heartbeats after preflight reads
  ([#2722](https://github.com/ditto-assistant/ditto-subnet/pull/2722),
  [`4b2e11a`](https://github.com/ditto-assistant/ditto-subnet/commit/4b2e11afd54183159d3431064c9cfff511d7736e))


## v0.353.2 (2026-10-06)

### Bug Fixes

- **platform**: Reuse exact-hash gamma preflight connection
  ([#2721](https://github.com/ditto-assistant/ditto-subnet/pull/2721),
  [`88933b3`](https://github.com/ditto-assistant/ditto-subnet/commit/88933b3826b04bf053f6b9c166d9a34c4bee0401))


## v0.353.1 (2026-10-05)

### Bug Fixes

- **infra**: Isolate recovery CI custody and repair snapshot attachment
  ([#2719](https://github.com/ditto-assistant/ditto-subnet/pull/2719),
  [`de92806`](https://github.com/ditto-assistant/ditto-subnet/commit/de928061367c91ad1a3a21f0206673cc940bfc3b))

- **platform**: Expose bounded gamma chain-read checkpoints
  ([#2720](https://github.com/ditto-assistant/ditto-subnet/pull/2720),
  [`2201cf5`](https://github.com/ditto-assistant/ditto-subnet/commit/2201cf56222aeec2d53ee4a804beae6362e781d6))

### Performance Improvements

- **treasury**: Reuse validated adjacent receipt parent proofs
  ([#2718](https://github.com/ditto-assistant/ditto-subnet/pull/2718),
  [`ba982aa`](https://github.com/ditto-assistant/ditto-subnet/commit/ba982aa389e5336cc90768297136e19570187c3e))


## v0.353.0 (2026-10-05)

### Bug Fixes

- **gamma**: Bound concurrent finalized proof reads
  ([#2717](https://github.com/ditto-assistant/ditto-subnet/pull/2717),
  [`45a4185`](https://github.com/ditto-assistant/ditto-subnet/commit/45a4185ce091bacfd0b180c61e877e48ab3d346b))

### Features

- **infra**: Add Platform PostgreSQL backup and restore paths (SN-49)
  ([#2690](https://github.com/ditto-assistant/ditto-subnet/pull/2690),
  [`c4736e5`](https://github.com/ditto-assistant/ditto-subnet/commit/c4736e5ab72f02f9d7f3321644767c104a5dcbb1))


## v0.352.0 (2026-10-05)

### Bug Fixes

- **benchmark**: Require screened images for scorer builds
  ([#2664](https://github.com/ditto-assistant/ditto-subnet/pull/2664),
  [`fc79560`](https://github.com/ditto-assistant/ditto-subnet/commit/fc79560c1fb40289dbcaead47a84ff6a574d596a))

- **coding**: Appease clippy 1.99 assert_is_empty in starter-kit test
  ([#2715](https://github.com/ditto-assistant/ditto-subnet/pull/2715),
  [`64d55ab`](https://github.com/ditto-assistant/ditto-subnet/commit/64d55ab1d98e85c111322bb9983f0dcac4f33c45))

- **coding-starter-kit**: Stop early enough for the wall-time report to reach the validator
  ([#2658](https://github.com/ditto-assistant/ditto-subnet/pull/2658),
  [`75ebc84`](https://github.com/ditto-assistant/ditto-subnet/commit/75ebc842edfe34be9c48988bf1897a0fe10bf1b7))

- **datagen**: Refuse .env credential directories in sanitized snapshots
  ([#2656](https://github.com/ditto-assistant/ditto-subnet/pull/2656),
  [`87ffe05`](https://github.com/ditto-assistant/ditto-subnet/commit/87ffe05bfddff320e60196b4ffa515793e93d1a3))

- **dittobench**: Bound the authoring-freeze ack by Platform's clock only
  ([#2628](https://github.com/ditto-assistant/ditto-subnet/pull/2628),
  [`2b1159c`](https://github.com/ditto-assistant/ditto-subnet/commit/2b1159ccd778f55a9c841bb44b7717afd975c3dc))

- **dittobench**: Hash capsule trees in the producer's Path order
  ([#2630](https://github.com/ditto-assistant/ditto-subnet/pull/2630),
  [`824d41d`](https://github.com/ditto-assistant/ditto-subnet/commit/824d41d3a8f0798c941a910c82f400d794f2fedd))

- **dittobench**: Keep a rejected build receipt's control-plane failure code
  ([#2632](https://github.com/ditto-assistant/ditto-subnet/pull/2632),
  [`8d31135`](https://github.com/ditto-assistant/ditto-subnet/commit/8d31135a3aecaac3659e242dcd2b70505c79f9aa))

- **dittobench**: Share the leader's embedding with coalesced requests
  ([#2636](https://github.com/ditto-assistant/ditto-subnet/pull/2636),
  [`05e8566`](https://github.com/ditto-assistant/ditto-subnet/commit/05e85662e0f55c5244ca153c383b869cdc7ac1ee))

- **miner-cli**: Keep a bad NETUID env var from crashing every command
  ([#2638](https://github.com/ditto-assistant/ditto-subnet/pull/2638),
  [`192ec04`](https://github.com/ditto-assistant/ditto-subnet/commit/192ec0424e9ecbf9f97a6ded30619b0c67114dfb))

- **relay**: Account close-time spool drops and stat-failure budget release
  ([#2713](https://github.com/ditto-assistant/ditto-subnet/pull/2713),
  [`e98406b`](https://github.com/ditto-assistant/ditto-subnet/commit/e98406bcd8a7c741a523bccca4bdc6ddb2ef141c))

- **relay**: Count trace records lost to a failed spool flush
  ([#2634](https://github.com/ditto-assistant/ditto-subnet/pull/2634),
  [`8d758c0`](https://github.com/ditto-assistant/ditto-subnet/commit/8d758c0f6c26ef7f3787433d60abb07cc7feea2a))

- **screener**: Require rootless executor by default
  ([#2665](https://github.com/ditto-assistant/ditto-subnet/pull/2665),
  [`c209192`](https://github.com/ditto-assistant/ditto-subnet/commit/c209192bfe081b25ba5cd822fefc790e008d8979))

- **treasury**: Wire signed Gamma guards into managed stacks
  ([#2716](https://github.com/ditto-assistant/ditto-subnet/pull/2716),
  [`cbb0c5f`](https://github.com/ditto-assistant/ditto-subnet/commit/cbb0c5f39328b145a769c00786f0e707fc93552e))

- **validator**: Drop weight receipts after a bounded conflict streak (#2712)
  ([#2714](https://github.com/ditto-assistant/ditto-subnet/pull/2714),
  [`ddba0b2`](https://github.com/ditto-assistant/ditto-subnet/commit/ddba0b2ffe6ded25b7e9c7964d76be7d9fde6765))

### Features

- **treasury**: Add guarded durable Gamma producer control
  ([#2711](https://github.com/ditto-assistant/ditto-subnet/pull/2711),
  [`769256f`](https://github.com/ditto-assistant/ditto-subnet/commit/769256f090f781f24e66b0ee6f73d3f76d69e19f))


## v0.351.1 (2026-10-05)

### Bug Fixes

- **platform**: Admit audited Subtensor v468-v473 source receipts
  ([#2710](https://github.com/ditto-assistant/ditto-subnet/pull/2710),
  [`182258e`](https://github.com/ditto-assistant/ditto-subnet/commit/182258e0214cb4306375ba71c4dcb923f99f2b20))


## v0.351.0 (2026-10-05)

### Bug Fixes

- **treasury**: Persist one-transfer canary ceiling
  ([#2705](https://github.com/ditto-assistant/ditto-subnet/pull/2705),
  [`5da08c5`](https://github.com/ditto-assistant/ditto-subnet/commit/5da08c56467c76fc11d959c1b502c1b0e65c05b2))

### Features

- **backroom**: Preflight exact Gamma policy and full weight setter fleet
  ([`4931b74`](https://github.com/ditto-assistant/ditto-subnet/commit/4931b74fdd7c349711b845c1580bf5b00beb6827))


## v0.350.0 (2026-10-05)

### Bug Fixes

- **infra**: Allow custody plan to inspect IAP policy metadata
  ([#2699](https://github.com/ditto-assistant/ditto-subnet/pull/2699),
  [`550babf`](https://github.com/ditto-assistant/ditto-subnet/commit/550babf0cb82cf62dc555d5013943a9def7796fc))

- **infra**: Permit custody workspace metadata enumeration
  ([#2697](https://github.com/ditto-assistant/ditto-subnet/pull/2697),
  [`c0f530e`](https://github.com/ditto-assistant/ditto-subnet/commit/c0f530e8ad36a2b1bf4520bf31c473655b9ff84c))

- **treasury**: Pin v473 without resetting collector history
  ([#2702](https://github.com/ditto-assistant/ditto-subnet/pull/2702),
  [`0ad11bb`](https://github.com/ditto-assistant/ditto-subnet/commit/0ad11bb5a0779d0885403207e6842a651622c396))

### Features

- **treasury**: Preserve used collector history during isolated custody transfer
  ([#2698](https://github.com/ditto-assistant/ditto-subnet/pull/2698),
  [`50fecc2`](https://github.com/ditto-assistant/ditto-subnet/commit/50fecc2ef001bdb5163daaa7c12a0fa21a831a40))


## v0.349.0 (2026-10-05)

### Bug Fixes

- **infra**: Preserve typed Gamma custody phase inputs
  ([#2696](https://github.com/ditto-assistant/ditto-subnet/pull/2696),
  [`7c92d60`](https://github.com/ditto-assistant/ditto-subnet/commit/7c92d600e08028f84f4775e604e2fb1c67f22b27))

- **treasury**: Bind tuple registration receipt fields
  ([#2693](https://github.com/ditto-assistant/ditto-subnet/pull/2693),
  [`862e7a7`](https://github.com/ditto-assistant/ditto-subnet/commit/862e7a7e2c383b4497edbefe9591dc2c9dcdfdaf))

- **treasury**: Retain collector history through Finney archive reads
  ([#2694](https://github.com/ditto-assistant/ditto-subnet/pull/2694),
  [`5a4430e`](https://github.com/ditto-assistant/ditto-subnet/commit/5a4430ee323061297899d6a5d1a26e5f428fab4d))

### Features

- **infra**: Isolate Gamma delegate custody in its own project
  ([#2695](https://github.com/ditto-assistant/ditto-subnet/pull/2695),
  [`14cf8fb`](https://github.com/ditto-assistant/ditto-subnet/commit/14cf8fbcd959517d0170c147c6f8081f68d74ad6))


## v0.348.7 (2026-10-05)

### Bug Fixes

- **preview**: Reclaim stranded snapshot dumps on the database VM
  ([#2689](https://github.com/ditto-assistant/ditto-subnet/pull/2689),
  [`5684704`](https://github.com/ditto-assistant/ditto-subnet/commit/5684704d9e25730d593e247bf5caaf2b87902b2b))

- **treasury**: Decode pinned SDK registration fee quotes
  ([#2691](https://github.com/ditto-assistant/ditto-subnet/pull/2691),
  [`ad2cc24`](https://github.com/ditto-assistant/ditto-subnet/commit/ad2cc24247c0af1e4699a902282697017583e665))

- **treasury**: Reconcile SCALE unit proxy receipts
  ([#2692](https://github.com/ditto-assistant/ditto-subnet/pull/2692),
  [`118a9b3`](https://github.com/ditto-assistant/ditto-subnet/commit/118a9b36e43e0720314a55972d8d7982afe979fc))


## v0.348.6 (2026-10-04)

### Bug Fixes

- **platform**: Retry review non-verdicts automatically instead of parking
  ([#2688](https://github.com/ditto-assistant/ditto-subnet/pull/2688),
  [`5637cfb`](https://github.com/ditto-assistant/ditto-subnet/commit/5637cfba86e583a9de736d82b68f9d056f935866))


## v0.348.5 (2026-10-03)

### Bug Fixes

- **screener**: Back off provider body faults instead of parking the review
  ([#2687](https://github.com/ditto-assistant/ditto-subnet/pull/2687),
  [`231d878`](https://github.com/ditto-assistant/ditto-subnet/commit/231d8788ec92c8686d67428fa61982eec8218f6d))


## v0.348.4 (2026-10-03)

### Bug Fixes

- **validator**: Replay a finished score through transient Platform 502s
  ([#2686](https://github.com/ditto-assistant/ditto-subnet/pull/2686),
  [`598022d`](https://github.com/ditto-assistant/ditto-subnet/commit/598022d695455c59e0a5d49ea1162aeb107f3a1f))


## v0.348.3 (2026-10-03)

### Bug Fixes

- **backroom**: Keep exclusive observer scope out of discovery
  ([#2685](https://github.com/ditto-assistant/ditto-subnet/pull/2685),
  [`07b3996`](https://github.com/ditto-assistant/ditto-subnet/commit/07b3996308825a9079a1d393209d2bcae3656801))


## v0.348.2 (2026-10-03)

### Bug Fixes

- **screener**: Roll fleet releases without draining every worker
  ([#2617](https://github.com/ditto-assistant/ditto-subnet/pull/2617),
  [`8ad92b7`](https://github.com/ditto-assistant/ditto-subnet/commit/8ad92b736e13c61cbd72364a0bc09eb0c06e83f4))


## v0.348.1 (2026-10-03)

### Bug Fixes

- **platform**: Report fingerprint backfill progress per batch and bound its memory
  ([#2684](https://github.com/ditto-assistant/ditto-subnet/pull/2684),
  [`7989e33`](https://github.com/ditto-assistant/ditto-subnet/commit/7989e338aa97cd0ed9cb424e8927df4fe5f61066))

- **treasury**: Skip only proven inactive collector history
  ([#2682](https://github.com/ditto-assistant/ditto-subnet/pull/2682),
  [`b3f15bf`](https://github.com/ditto-assistant/ditto-subnet/commit/b3f15bf8446024733cdc2516d415e56d40940109))


## v0.348.0 (2026-10-03)

### Bug Fixes

- **platform**: Commit the line bundle on reference refresh and add a protected fingerprint backfill
  ([#2678](https://github.com/ditto-assistant/ditto-subnet/pull/2678),
  [`520c807`](https://github.com/ditto-assistant/ditto-subnet/commit/520c807d225b19db4fd66ad57fb2f3335bbdb940))

- **treasury**: Audit Finney v472 and accept empty collector positions
  ([#2680](https://github.com/ditto-assistant/ditto-subnet/pull/2680),
  [`5291d62`](https://github.com/ditto-assistant/ditto-subnet/commit/5291d62cc80329021a36a423dc50fa8fc94f4365))

- **treasury**: Bootstrap unowned collector registration
  ([#2677](https://github.com/ditto-assistant/ditto-subnet/pull/2677),
  [`abe59d8`](https://github.com/ditto-assistant/ditto-subnet/commit/abe59d8b896ca5a2bb0b4f95f80319e590d79ca6))

- **treasury**: Make collector RPC plan enablement explicit
  ([#2681](https://github.com/ditto-assistant/ditto-subnet/pull/2681),
  [`20e4abf`](https://github.com/ditto-assistant/ditto-subnet/commit/20e4abf5b3f7d0d788c92595a2a43b2b32ca65b0))

### Features

- **treasury**: Prepare sealed collector Finney RPC egress
  ([#2679](https://github.com/ditto-assistant/ditto-subnet/pull/2679),
  [`193f177`](https://github.com/ditto-assistant/ditto-subnet/commit/193f177edb632040f7730b7c83075bcf617bfb47))


## v0.347.0 (2026-10-03)

### Features

- **platform**: Hold module-split copies on a line-level anti-copy channel
  ([#2676](https://github.com/ditto-assistant/ditto-subnet/pull/2676),
  [`3667aac`](https://github.com/ditto-assistant/ditto-subnet/commit/3667aac36f889e949bfefef53d7ac91ac55b3317))


## v0.346.1 (2026-10-03)

### Bug Fixes

- **screener**: Survive transient provider faults and lost image completions
  ([#2675](https://github.com/ditto-assistant/ditto-subnet/pull/2675),
  [`de11000`](https://github.com/ditto-assistant/ditto-subnet/commit/de11000d6ef8a483b43435519e6ff73fd361dec5))


## v0.346.0 (2026-10-02)

### Features

- **screener**: Lead on v13 I7 executor/router and I5 argument-grammar shapes
  ([#2671](https://github.com/ditto-assistant/ditto-subnet/pull/2671),
  [`3728a06`](https://github.com/ditto-assistant/ditto-subnet/commit/3728a0636c6f59c9cbf0b78abb1731f312a31a26))


## v0.345.0 (2026-10-02)

### Features

- **screener**: Reject a v13 breach the independent L3 adjudicator confirmed
  ([#2670](https://github.com/ditto-assistant/ditto-subnet/pull/2670),
  [`d45e55f`](https://github.com/ditto-assistant/ditto-subnet/commit/d45e55f035ab565d56a55767f10b8a97c96386a2))


## v0.344.2 (2026-10-02)

### Bug Fixes

- **screener**: Name a relayed provider outage a provider fault
  ([#2669](https://github.com/ditto-assistant/ditto-subnet/pull/2669),
  [`9af9364`](https://github.com/ditto-assistant/ditto-subnet/commit/9af9364fddb188498e0a0f5a010020bcba3dac11))


## v0.344.1 (2026-10-02)

### Bug Fixes

- **dashboard**: Stop labeling every held submission as deferred source review
  ([#2668](https://github.com/ditto-assistant/ditto-subnet/pull/2668),
  [`afdc5dc`](https://github.com/ditto-assistant/ditto-subnet/commit/afdc5dca48648e263440fb980842b490c738fa0f))


## v0.344.0 (2026-10-02)

### Features

- **screening**: Finalize repeated static-inconclusive reviews as policy v13 V2
  ([#2667](https://github.com/ditto-assistant/ditto-subnet/pull/2667),
  [`3d2ffe5`](https://github.com/ditto-assistant/ditto-subnet/commit/3d2ffe5cbe4a019368aa7d9ff87886b1b639377c))


## v0.343.3 (2026-10-02)

### Bug Fixes

- **infra**: Lock collector delegate generation permissions
  ([#2648](https://github.com/ditto-assistant/ditto-subnet/pull/2648),
  [`6ba27fd`](https://github.com/ditto-assistant/ditto-subnet/commit/6ba27fdffda370a56738f76ebc6e9a36230cb957))

- **infra**: Review the screener fleet through OpenRouter again
  ([#2659](https://github.com/ditto-assistant/ditto-subnet/pull/2659),
  [`29fad4a`](https://github.com/ditto-assistant/ditto-subnet/commit/29fad4acc71e0b1d553e1ee900b0f4cbe92e56c9))

- **infra**: Seal collector delegate first-version access
  ([#2649](https://github.com/ditto-assistant/ditto-subnet/pull/2649),
  [`2b4bd9a`](https://github.com/ditto-assistant/ditto-subnet/commit/2b4bd9a5fa862d564c66f0153dbf2ba9aafb936a))

- **validator**: Commit a fresh weight request for each chain epoch of…
  ([#2662](https://github.com/ditto-assistant/ditto-subnet/pull/2662),
  [`1ef22c0`](https://github.com/ditto-assistant/ditto-subnet/commit/1ef22c042180eb9e3d17c0183e145b3bfd1a58bc))

### Chores

- Stage verified collector delegate arming
  ([#2647](https://github.com/ditto-assistant/ditto-subnet/pull/2647),
  [`d69a7e0`](https://github.com/ditto-assistant/ditto-subnet/commit/d69a7e048e81f2538b4219e7ddc52136811c8612))


## v0.343.2 (2026-10-02)

### Bug Fixes

- **screener**: Name review-credit exhaustion and stop claiming on it
  ([#2646](https://github.com/ditto-assistant/ditto-subnet/pull/2646),
  [`0b8d7a1`](https://github.com/ditto-assistant/ditto-subnet/commit/0b8d7a1822510e80763699316a9b77ab8cc87adf))


## v0.343.1 (2026-10-02)

### Bug Fixes

- Isolate collector custody state and backend bootstrap
  ([#2645](https://github.com/ditto-assistant/ditto-subnet/pull/2645),
  [`08626dd`](https://github.com/ditto-assistant/ditto-subnet/commit/08626dd2995c1c8ca49d74ccf28f2af0b06d8e89))

### Chores

- Stage reviewed collector custody bootstrap intent
  ([#2644](https://github.com/ditto-assistant/ditto-subnet/pull/2644),
  [`c904afe`](https://github.com/ditto-assistant/ditto-subnet/commit/c904afec616b2763aa158332e8d37a26dec2eb4b))


## v0.343.0 (2026-10-01)

### Features

- Stage isolated collector delegate custody
  ([#2643](https://github.com/ditto-assistant/ditto-subnet/pull/2643),
  [`e1b86b2`](https://github.com/ditto-assistant/ditto-subnet/commit/e1b86b2a673add3572febc35f7159b02e0f8ce37))


## v0.342.1 (2026-10-01)

### Bug Fixes

- **screener**: Escalate a v13 L1 that runs out of time to the deep review
  ([#2642](https://github.com/ditto-assistant/ditto-subnet/pull/2642),
  [`5e223e0`](https://github.com/ditto-assistant/ditto-subnet/commit/5e223e06b81e3457ea901da7d80a3fdc8674db46))


## v0.342.0 (2026-10-01)

### Bug Fixes

- **screener**: Wait out Ditto Router deploy 401s instead of discarding reviews
  ([#2641](https://github.com/ditto-assistant/ditto-subnet/pull/2641),
  [`1362729`](https://github.com/ditto-assistant/ditto-subnet/commit/13627299639546431d6d832d854a3e803334a7cf))

### Features

- **treasury**: Add durable separate-user selector handoff
  ([#2622](https://github.com/ditto-assistant/ditto-subnet/pull/2622),
  [`213afd2`](https://github.com/ditto-assistant/ditto-subnet/commit/213afd2a191279de74beb61fa4f35bbd3d5bccb0))


## v0.341.1 (2026-10-01)

### Bug Fixes

- **backroom**: Publish portable scorer cohort writer schemas to refreshed MCP clients
  ([#2613](https://github.com/ditto-assistant/ditto-subnet/pull/2613),
  [`0746f2c`](https://github.com/ditto-assistant/ditto-subnet/commit/0746f2c1271c346dc2242f2ddd6b5994bba78803))

- **screener**: Bound same-site L1 lead paraphrases for L2
  ([#2614](https://github.com/ditto-assistant/ditto-subnet/pull/2614),
  [`34e3d84`](https://github.com/ditto-assistant/ditto-subnet/commit/34e3d84cc1501df792f9a774b135f4ea787d9ac8))

- **screener**: Give unsettled policy-v13 reviews a path to CLEAR or REJECT
  ([#2626](https://github.com/ditto-assistant/ditto-subnet/pull/2626),
  [`7aef250`](https://github.com/ditto-assistant/ditto-subnet/commit/7aef25026ffb5860e982596861fd7576f368f5ad))

- **validator**: Verify the provisional incumbent's score proofs before folding it
  ([#2615](https://github.com/ditto-assistant/ditto-subnet/pull/2615),
  [`f502776`](https://github.com/ditto-assistant/ditto-subnet/commit/f5027765d7322b680b444f6d3125dc474f705198))

### Refactoring

- **screening-protocol**: Share one screening reason-code registry across worker and Platform
  ([#2616](https://github.com/ditto-assistant/ditto-subnet/pull/2616),
  [`a8b7705`](https://github.com/ditto-assistant/ditto-subnet/commit/a8b770539172afa6a7b5add118f1be70be50d639))


## v0.341.0 (2026-10-01)

### Bug Fixes

- **platform**: Let the V13 scorer cohort follow its unanimous release
  ([#2623](https://github.com/ditto-assistant/ditto-subnet/pull/2623),
  [`c9073eb`](https://github.com/ditto-assistant/ditto-subnet/commit/c9073ebc8af709bcfc87c475de6bfd745c822b12))

### Features

- **treasury**: Stage supervised receipt observer deployment
  ([#2621](https://github.com/ditto-assistant/ditto-subnet/pull/2621),
  [`282b721`](https://github.com/ditto-assistant/ditto-subnet/commit/282b72141bf1bb61bae1283a94510411f6fcc192))


## v0.340.0 (2026-10-01)

### Features

- **backroom**: Add receipt-only treasury observer OAuth
  ([#2620](https://github.com/ditto-assistant/ditto-subnet/pull/2620),
  [`f47ca3f`](https://github.com/ditto-assistant/ditto-subnet/commit/f47ca3f14f7d561f0efa34407428dad32446dd5a))


## v0.339.0 (2026-10-01)

### Features

- **treasury**: Ingest verified service and vendor receipts
  ([#2618](https://github.com/ditto-assistant/ditto-subnet/pull/2618),
  [`f44bc8d`](https://github.com/ditto-assistant/ditto-subnet/commit/f44bc8d3c9b4e2e6e161e162c9b9bbd9ad8a0a6d))


## v0.338.0 (2026-10-01)

### Features

- **treasury**: Bind service weights to offline approved epochs
  ([`2c61870`](https://github.com/ditto-assistant/ditto-subnet/commit/2c6187057edf07545f497e655d77c3079528fe00))


## v0.337.0 (2026-10-01)

### Chores

- **tests**: Time busy claim gate from actual query
  ([`26cddd4`](https://github.com/ditto-assistant/ditto-subnet/commit/26cddd4f35d74b1d9ceb55445cd510fc42ca49b5))

### Features

- **treasury**: Verify pinned offline policy approval
  ([`f3f01ba`](https://github.com/ditto-assistant/ditto-subnet/commit/f3f01baf315a5e29083ae66d3832b27bc08e0470))


## v0.336.0 (2026-10-01)

### Features

- **treasury**: Observe finalized collector identity in shadow
  ([`cbf99cf`](https://github.com/ditto-assistant/ditto-subnet/commit/cbf99cf87dca1572c628957072a5cb1a81fd8e73))


## v0.335.0 (2026-10-01)

### Bug Fixes

- **treasury**: Exclude paused collector from miner payouts
  ([#2606](https://github.com/ditto-assistant/ditto-subnet/pull/2606),
  [`3226b27`](https://github.com/ditto-assistant/ditto-subnet/commit/3226b272e133c13e0935c94c52a9c2c7a547dc74))

### Features

- **treasury**: Pin shadow collector policy in epoch ledger
  ([#2608](https://github.com/ditto-assistant/ditto-subnet/pull/2608),
  [`d1b91cd`](https://github.com/ditto-assistant/ditto-subnet/commit/d1b91cd235642d476c297d9172a472e40df6c2e8))

- **treasury**: Stage confined collector recovery and distributions
  ([#2607](https://github.com/ditto-assistant/ditto-subnet/pull/2607),
  [`4c65e6f`](https://github.com/ditto-assistant/ditto-subnet/commit/4c65e6f3271be1786ebfe4b73123dd8d45c6d906))


## v0.334.0 (2026-09-30)

### Bug Fixes

- **platform**: Close active quarantines behind terminal ATH rulings
  ([#2554](https://github.com/ditto-assistant/ditto-subnet/pull/2554),
  [`5f0ebdb`](https://github.com/ditto-assistant/ditto-subnet/commit/5f0ebdbfef7cee4fd6a887d9aa36e0749e714184))

- **platform**: Judge exact-source canary guards in the Backroom preflight
  ([#2545](https://github.com/ditto-assistant/ditto-subnet/pull/2545),
  [`ddd8fa2`](https://github.com/ditto-assistant/ditto-subnet/commit/ddd8fa26eef9e2003cb873d6c9caf0b55f829dcf))

### Features

- **platform**: Make the scoring lease TTL a Backroom-revisioned setting
  ([#2551](https://github.com/ditto-assistant/ditto-subnet/pull/2551),
  [`169545d`](https://github.com/ditto-assistant/ditto-subnet/commit/169545db60e0d64d28fc806abb73c077ba577b57))


## v0.333.1 (2026-09-30)

### Bug Fixes

- **screener**: Require successful source reads for safe coverage
  ([#2605](https://github.com/ditto-assistant/ditto-subnet/pull/2605),
  [`2f4e489`](https://github.com/ditto-assistant/ditto-subnet/commit/2f4e489e936b2138fa3c44a4ac3b24d61f05f6f7))


## v0.333.0 (2026-09-30)

### Features

- **treasury**: Add service wallet controls and Gamma beta transparency
  ([#2602](https://github.com/ditto-assistant/ditto-subnet/pull/2602),
  [`00f8c81`](https://github.com/ditto-assistant/ditto-subnet/commit/00f8c81d653ec3b893ad3ab40ad0739069d8ce38))


## v0.332.3 (2026-09-30)

### Bug Fixes

- **screener**: Preserve v13 proof across prompt revisions
  ([#2603](https://github.com/ditto-assistant/ditto-subnet/pull/2603),
  [`205b18b`](https://github.com/ditto-assistant/ditto-subnet/commit/205b18b71d86e22c2ba12c7cd85bb7dd7bf1fd9c))


## v0.332.2 (2026-09-30)

### Bug Fixes

- **screener**: Mask source literals by language
  ([#2565](https://github.com/ditto-assistant/ditto-subnet/pull/2565),
  [`c700053`](https://github.com/ditto-assistant/ditto-subnet/commit/c700053a7f14b55d893a4471389f3577aa3c398a))


## v0.332.1 (2026-09-30)

### Bug Fixes

- **platform**: Bind treasury policy actor to bearer principal
  ([#2330](https://github.com/ditto-assistant/ditto-subnet/pull/2330),
  [`4b75960`](https://github.com/ditto-assistant/ditto-subnet/commit/4b75960c8212f71a2d453699578251909b73fe3c))

- **treasury**: Block live dispatch until authorization is verified
  ([#2331](https://github.com/ditto-assistant/ditto-subnet/pull/2331),
  [`8786bfb`](https://github.com/ditto-assistant/ditto-subnet/commit/8786bfb51679f3474384ae0b5d1f23641d24e80a))

- **validator**: Cap statistical bands across KOTH fold
  ([#2594](https://github.com/ditto-assistant/ditto-subnet/pull/2594),
  [`831bf72`](https://github.com/ditto-assistant/ditto-subnet/commit/831bf720433aec44204d5963ce38588bffd0f8ae))


## v0.332.0 (2026-09-30)

### Bug Fixes

- Bound miner screening review outcome without provisional clear
  ([#2597](https://github.com/ditto-assistant/ditto-subnet/pull/2597),
  [`9035d61`](https://github.com/ditto-assistant/ditto-subnet/commit/9035d61b4624d20e5768ad8cb9af3582744edc46))

- **screener**: Stage current starter provenance for release gate
  ([#2601](https://github.com/ditto-assistant/ditto-subnet/pull/2601),
  [`364dc99`](https://github.com/ditto-assistant/ditto-subnet/commit/364dc99a7aee4ecc0ce75ce432023410494c732a))

### Features

- **dittobench**: Add v14 action-scoped declarative scoring
  ([#2540](https://github.com/ditto-assistant/ditto-subnet/pull/2540),
  [`17c01a6`](https://github.com/ditto-assistant/ditto-subnet/commit/17c01a658cdd4ad3a9f2a2d6615cdf0223f56348))


## v0.331.5 (2026-09-30)

### Bug Fixes

- **platform**: Rebase bounded court-key retry after canary pin migration
  ([#2599](https://github.com/ditto-assistant/ditto-subnet/pull/2599),
  [`8cb1407`](https://github.com/ditto-assistant/ditto-subnet/commit/8cb1407a48c114e484ae14b018acf41d43799ef4))

- **platform**: Reserve production workers from report canaries after pinning
  ([#2598](https://github.com/ditto-assistant/ditto-subnet/pull/2598),
  [`086e572`](https://github.com/ditto-assistant/ditto-subnet/commit/086e572eaa522a51cb9a353a2938b0d8e6fa46ce))


## v0.331.4 (2026-09-30)

### Bug Fixes

- Redact public continual retest seeds
  ([#2595](https://github.com/ditto-assistant/ditto-subnet/pull/2595),
  [`acf5f5d`](https://github.com/ditto-assistant/ditto-subnet/commit/acf5f5debe9414cd296c8f9f5d882f406872bed7))

- **platform**: Bind L2 report canaries to a pinned review-settings revision
  ([#2562](https://github.com/ditto-assistant/ditto-subnet/pull/2562),
  [`614deee`](https://github.com/ditto-assistant/ditto-subnet/commit/614deee804f8de248f0453740bde8b8903305b9c))

- **screener**: Retain served Rust cfg test citations
  ([`84fbf51`](https://github.com/ditto-assistant/ditto-subnet/commit/84fbf51a27c4f66ca8f922083b9b1abd6834e0c6))

- **validator**: Reject ledger rows below the signed-receipt contract
  ([#2592](https://github.com/ditto-assistant/ditto-subnet/pull/2592),
  [`0dd32f3`](https://github.com/ditto-assistant/ditto-subnet/commit/0dd32f3e296e52a3f89c10f4ce075488de7ac22b))


## v0.331.3 (2026-09-30)

### Bug Fixes

- **backroom**: Expose signed fixture worker capability
  ([#2591](https://github.com/ditto-assistant/ditto-subnet/pull/2591),
  [`2c0ca27`](https://github.com/ditto-assistant/ditto-subnet/commit/2c0ca2786421e74c6a460ebd4130090a2ff7b7a1))

- **screener**: Account for manifest-matched starter model in review leads
  ([#2590](https://github.com/ditto-assistant/ditto-subnet/pull/2590),
  [`1e1bc38`](https://github.com/ditto-assistant/ditto-subnet/commit/1e1bc387809f6a784654000d111885781fb780fc))

- **screener-orchestrator**: Record each deferred GCE scale-in once
  ([#2564](https://github.com/ditto-assistant/ditto-subnet/pull/2564),
  [`3856518`](https://github.com/ditto-assistant/ditto-subnet/commit/3856518c044cbc5952c9778337949331e1cdb742))


## v0.331.2 (2026-09-30)

### Bug Fixes

- **screener**: Classify provider limits without logging upstream text
  ([#2589](https://github.com/ditto-assistant/ditto-subnet/pull/2589),
  [`95b0998`](https://github.com/ditto-assistant/ditto-subnet/commit/95b0998ec75136d90569a557e1b228565086b4ac))


## v0.331.1 (2026-09-30)

### Bug Fixes

- **screener**: Stage starter provenance and check drift
  ([#2588](https://github.com/ditto-assistant/ditto-subnet/pull/2588),
  [`8b6d202`](https://github.com/ditto-assistant/ditto-subnet/commit/8b6d20240e339aa6a61182319963d80396eb92dc))


## v0.331.0 (2026-09-30)

### Bug Fixes

- **platform**: Define name-claim entrenchment by earliest full-benchmark scored upload
  ([#2541](https://github.com/ditto-assistant/ditto-subnet/pull/2541),
  [`9ac62a9`](https://github.com/ditto-assistant/ditto-subnet/commit/9ac62a95736c89bf45dd15f541aabbad970b6c90))

- **platform**: Show a neutral reason for the top-five double-check hold
  ([#2547](https://github.com/ditto-assistant/ditto-subnet/pull/2547),
  [`d490498`](https://github.com/ditto-assistant/ditto-subnet/commit/d490498accc81caaf45a857101c326c7ead6f7d5))

- **validator**: Keep the weight loop alive when a ledger read fails
  ([#2579](https://github.com/ditto-assistant/ditto-subnet/pull/2579),
  [`3e977e3`](https://github.com/ditto-assistant/ditto-subnet/commit/3e977e3225b031d71df2f3e70942d8ffc4e07482))

### Features

- **backroom**: Route score reads to the continual retest diagnostic
  ([#2542](https://github.com/ditto-assistant/ditto-subnet/pull/2542),
  [`a7d2b7a`](https://github.com/ditto-assistant/ditto-subnet/commit/a7d2b7a064a3867aeca2b63a3a1a78f7c6b87f70))

- **platform**: Expose the exact lease seed on validator assignments
  ([#2556](https://github.com/ditto-assistant/ditto-subnet/pull/2556),
  [`9dfdc24`](https://github.com/ditto-assistant/ditto-subnet/commit/9dfdc24b9d9b25cc6a85d2f9118791d079832a00))

### Performance Improvements

- **screener**: Hash provenance archive members in one pass
  ([#2546](https://github.com/ditto-assistant/ditto-subnet/pull/2546),
  [`b3dbd89`](https://github.com/ditto-assistant/ditto-subnet/commit/b3dbd891f81cdf290bd7cd1b4e8148d4e09c91e2))

### Testing

- **screener**: Package the starter kit like submit in the daily E2E
  ([#2544](https://github.com/ditto-assistant/ditto-subnet/pull/2544),
  [`5db4a8f`](https://github.com/ditto-assistant/ditto-subnet/commit/5db4a8f449dc5c0b6b844943370d365797885056))


## v0.330.16 (2026-09-30)

### Bug Fixes

- **screener**: Require explicit generator answer path
  ([#2587](https://github.com/ditto-assistant/ditto-subnet/pull/2587),
  [`7ae6be9`](https://github.com/ditto-assistant/ditto-subnet/commit/7ae6be9f8a5e7e355f894e1fb373ca0c70d0025a))


## v0.330.15 (2026-09-30)

### Bug Fixes

- **screener**: Retain unresolved generator source holds
  ([#2586](https://github.com/ditto-assistant/ditto-subnet/pull/2586),
  [`138bad8`](https://github.com/ditto-assistant/ditto-subnet/commit/138bad8449c1f704a7ba374cbf45d8a4e0ff7a06))


## v0.330.14 (2026-09-30)

### Bug Fixes

- **screener**: Steer repeated L1 concern notes to new evidence
  ([#2585](https://github.com/ditto-assistant/ditto-subnet/pull/2585),
  [`e3417ee`](https://github.com/ditto-assistant/ditto-subnet/commit/e3417eec9c8d2f46454a8697b69f03839d63142b))


## v0.330.13 (2026-09-30)

### Bug Fixes

- **screener**: Require signed I5 causal proof for V13
  ([#2583](https://github.com/ditto-assistant/ditto-subnet/pull/2583),
  [`98c0ae2`](https://github.com/ditto-assistant/ditto-subnet/commit/98c0ae282f9bbbec0577da6c6bd5896543037109))


## v0.330.12 (2026-09-30)

### Bug Fixes

- **screener**: Require I5 causality for money prompts
  ([#2581](https://github.com/ditto-assistant/ditto-subnet/pull/2581),
  [`8d1d180`](https://github.com/ditto-assistant/ditto-subnet/commit/8d1d180cbab3dde6764da85625bb02d3eb62c135))


## v0.330.11 (2026-09-30)

### Bug Fixes

- **screener**: Collapse duplicate L1 lead summaries for L2
  ([#2577](https://github.com/ditto-assistant/ditto-subnet/pull/2577),
  [`512a701`](https://github.com/ditto-assistant/ditto-subnet/commit/512a701667d6cd5b275e8cb2a51ea24ac4e5baa2))


## v0.330.10 (2026-09-30)

### Bug Fixes

- **screener**: Bind provider leads to scored runtime selector
  ([#2573](https://github.com/ditto-assistant/ditto-subnet/pull/2573),
  [`5db8953`](https://github.com/ditto-assistant/ditto-subnet/commit/5db89530d8a4f515fff555bb11bf8d70e28de491))


## v0.330.9 (2026-09-30)

### Bug Fixes

- **screener**: Sign bounded dossier gap components
  ([#2572](https://github.com/ditto-assistant/ditto-subnet/pull/2572),
  [`fb691f8`](https://github.com/ditto-assistant/ditto-subnet/commit/fb691f8804847fa50a6a5b381c0de060702df1a4))


## v0.330.8 (2026-09-29)

### Bug Fixes

- **screener**: Require source read before L2-only safe result
  ([#2570](https://github.com/ditto-assistant/ditto-subnet/pull/2570),
  [`cc468cf`](https://github.com/ditto-assistant/ditto-subnet/commit/cc468cff5c08a5f5a0411124796b402261e89ad3))


## v0.330.7 (2026-09-29)

### Bug Fixes

- **screener**: Sign bounded L2 inconclusive evidence labels
  ([#2569](https://github.com/ditto-assistant/ditto-subnet/pull/2569),
  [`fc85dc3`](https://github.com/ditto-assistant/ditto-subnet/commit/fc85dc31d14addb949a68910e6142167044103ca))


## v0.330.6 (2026-09-29)

### Bug Fixes

- **platform**: Repin canonical starter fixture to v0.330.5
  ([#2558](https://github.com/ditto-assistant/ditto-subnet/pull/2558),
  [`a3ae815`](https://github.com/ditto-assistant/ditto-subnet/commit/a3ae8156294c89ca1ecad4e76b7725605a2c3a13))


## v0.330.5 (2026-09-29)

### Bug Fixes

- **starter**: Report blocked legacy tool calls separately
  ([#2552](https://github.com/ditto-assistant/ditto-subnet/pull/2552),
  [`d916458`](https://github.com/ditto-assistant/ditto-subnet/commit/d9164584d44094c51dd6f852faee12437543a0cf))


## v0.330.4 (2026-09-29)

### Bug Fixes

- **platform**: Repin canonical starter fixture to v0.330.3
  ([#2543](https://github.com/ditto-assistant/ditto-subnet/pull/2543),
  [`9b4a968`](https://github.com/ditto-assistant/ditto-subnet/commit/9b4a9682ae3396b35863e57de24dee696fc8497d))


## v0.330.3 (2026-09-29)

### Bug Fixes

- **dittobench**: Account for receipt replays separately from effects
  ([#2538](https://github.com/ditto-assistant/ditto-subnet/pull/2538),
  [`7275de0`](https://github.com/ditto-assistant/ditto-subnet/commit/7275de095b1743716fa5f6b2e84b6ea12eb17b3b))

- **starter-kit**: Block legacy repeat after unknown tool delivery
  ([#2539](https://github.com/ditto-assistant/ditto-subnet/pull/2539),
  [`55bcca4`](https://github.com/ditto-assistant/ditto-subnet/commit/55bcca4eecbeb7d1d7214ede50d23286cdea8aac))


## v0.330.2 (2026-09-29)

### Bug Fixes

- **screener**: Integrate zero-admission and lease-safe fleet recovery
  ([#2536](https://github.com/ditto-assistant/ditto-subnet/pull/2536),
  [`861814b`](https://github.com/ditto-assistant/ditto-subnet/commit/861814b58a38c0582e9fc73848566d1b6fe8c325))


## v0.330.1 (2026-09-29)

### Bug Fixes

- **platform**: Repin canonical starter fixture to v0.330.0
  ([#2537](https://github.com/ditto-assistant/ditto-subnet/pull/2537),
  [`6fc5a27`](https://github.com/ditto-assistant/ditto-subnet/commit/6fc5a2783077d6e25072e9599cb90a560453ae8c))


## v0.330.0 (2026-09-29)

### Bug Fixes

- **screener**: Check v13 lease freshness at claim receipt
  ([#2526](https://github.com/ditto-assistant/ditto-subnet/pull/2526),
  [`9c702f9`](https://github.com/ditto-assistant/ditto-subnet/commit/9c702f928255c2e2609eb6a60af4b5e77a2a8791))

- **screener**: Classify L1 lease expiry during a model turn
  ([#2518](https://github.com/ditto-assistant/ditto-subnet/pull/2518),
  [`8199987`](https://github.com/ditto-assistant/ditto-subnet/commit/81999872f67d5835bed0c5ce17e5dbde82935162))

- **screener**: Keep lease budgets live and start court clock at court start
  ([#2521](https://github.com/ditto-assistant/ditto-subnet/pull/2521),
  [`7b73bf5`](https://github.com/ditto-assistant/ditto-subnet/commit/7b73bf5083aed56ad065dcd79a5778d95c22a0b4))

- **screener**: Preserve deciding reasons in signed verdicts
  ([#2511](https://github.com/ditto-assistant/ditto-subnet/pull/2511),
  [`1a759f1`](https://github.com/ditto-assistant/ditto-subnet/commit/1a759f1da71f3c9c7289b5538ba5395dbcc180ef))

- **screener**: Prune fleet release artifacts safely
  ([#2519](https://github.com/ditto-assistant/ditto-subnet/pull/2519),
  [`5a43fd2`](https://github.com/ditto-assistant/ditto-subnet/commit/5a43fd23a6a89c420ea42ef37235de3e5dd69f37))

- **screener**: Recover rejected verdicts and auth-only failures
  ([#2523](https://github.com/ditto-assistant/ditto-subnet/pull/2523),
  [`f4d79ba`](https://github.com/ditto-assistant/ditto-subnet/commit/f4d79baf6af9a9981ec52fddea894a4b8ea17f89))

- **screener**: Settle durably claimed attempts
  ([#2524](https://github.com/ditto-assistant/ditto-subnet/pull/2524),
  [`298432f`](https://github.com/ditto-assistant/ditto-subnet/commit/298432fb84ceca094f84c7704b8d1ad63730119c))

- **upload**: Expire signed upload requests after five minutes
  ([#2353](https://github.com/ditto-assistant/ditto-subnet/pull/2353),
  [`3e6e051`](https://github.com/ditto-assistant/ditto-subnet/commit/3e6e0514857e6ca2c97574c9db19b0e1f01ca474))

### Features

- **miner**: Bind uncertain tool retries across model turns
  ([#2535](https://github.com/ditto-assistant/ditto-subnet/pull/2535),
  [`575cd31`](https://github.com/ditto-assistant/ditto-subnet/commit/575cd317754db24b96009204ad73a7ac36b1c9aa))

- **miner**: Consume opt-in tool effect receipts
  ([#2534](https://github.com/ditto-assistant/ditto-subnet/pull/2534),
  [`e2fe86a`](https://github.com/ditto-assistant/ditto-subnet/commit/e2fe86a8b152a9e2ca962e016b108ed091475e5a))


## v0.329.1 (2026-09-29)

### Bug Fixes

- **screener**: Retain verified image for v13 court holds
  ([#2516](https://github.com/ditto-assistant/ditto-subnet/pull/2516),
  [`90b5e4c`](https://github.com/ditto-assistant/ditto-subnet/commit/90b5e4c05d62bc1e62d505ecdad00872bfa90630))

### Documentation

- Correct starter violation control identity
  ([#2533](https://github.com/ditto-assistant/ditto-subnet/pull/2533),
  [`bfeaf16`](https://github.com/ditto-assistant/ditto-subnet/commit/bfeaf16659cf25298d4d9f53917de0f9a36c4d31))


## v0.329.0 (2026-09-29)

### Features

- **backroom**: Stage managed operator proof binding
  ([#2532](https://github.com/ditto-assistant/ditto-subnet/pull/2532),
  [`1e1d04d`](https://github.com/ditto-assistant/ditto-subnet/commit/1e1d04d811e3c52b82cf8ffd3ce30c8cc1dcfcf4))


## v0.328.0 (2026-09-29)

### Features

- Add report-only canonical starter source control
  ([#2525](https://github.com/ditto-assistant/ditto-subnet/pull/2525),
  [`c7767c9`](https://github.com/ditto-assistant/ditto-subnet/commit/c7767c912914d423a315a97d1dbca82f3eef5524))


## v0.327.0 (2026-09-29)

### Features

- **v13**: Bind tool receipt retries to model emissions
  ([#2531](https://github.com/ditto-assistant/ditto-subnet/pull/2531),
  [`f3a9f9b`](https://github.com/ditto-assistant/ditto-subnet/commit/f3a9f9b7620eeb2111d55807c2f12ecbaf21eaf7))


## v0.326.0 (2026-09-29)

### Features

- **bench**: Add opt-in tool effect receipts
  ([#2530](https://github.com/ditto-assistant/ditto-subnet/pull/2530),
  [`9071006`](https://github.com/ditto-assistant/ditto-subnet/commit/9071006739c9ccba16df352f734255b1bea4c248))


## v0.325.3 (2026-09-28)

### Bug Fixes

- **backroom**: Require write scope for MCP write tools
  ([#2382](https://github.com/ditto-assistant/ditto-subnet/pull/2382),
  [`e416d7c`](https://github.com/ditto-assistant/ditto-subnet/commit/e416d7cb882cc87ace157ba0590c105a26a21114))

- **coding-starter-kit**: Release a run's claim when the request is dropped
  ([#2383](https://github.com/ditto-assistant/ditto-subnet/pull/2383),
  [`ac3e6c1`](https://github.com/ditto-assistant/ditto-subnet/commit/ac3e6c1561ae8fd33569d7e63a812d41f4593c44))

- **dashboard**: Keep a deep-linked leaderboard page while data loads
  ([#2403](https://github.com/ditto-assistant/ditto-subnet/pull/2403),
  [`dbb2aeb`](https://github.com/ditto-assistant/ditto-subnet/commit/dbb2aeb6837120b9fa790cdccbcce8fdda31cc46))

- **dashboard**: Label an unranked provisional run instead of printing a null rank
  ([#2401](https://github.com/ditto-assistant/ditto-subnet/pull/2401),
  [`99f7c2e`](https://github.com/ditto-assistant/ditto-subnet/commit/99f7c2eaf9410f07c5831be3b19dd105702089bc))

- **dittobench-api**: Pin git source builds to commit SHAs
  ([#2326](https://github.com/ditto-assistant/ditto-subnet/pull/2326),
  [`3bdee0f`](https://github.com/ditto-assistant/ditto-subnet/commit/3bdee0fa48ff4c10bc767814bb3d12e27dd4e2e0))

- **miner-cli**: Report a truncated tarball as a failed check instead of crashing
  ([#2502](https://github.com/ditto-assistant/ditto-subnet/pull/2502),
  [`b7f3a14`](https://github.com/ditto-assistant/ditto-subnet/commit/b7f3a1408738a12d1bf8a6e5ccc4412ee100fcd6))

- **platform**: Pass deploy config over SSH stdin
  ([#2329](https://github.com/ditto-assistant/ditto-subnet/pull/2329),
  [`12dcbec`](https://github.com/ditto-assistant/ditto-subnet/commit/12dcbecb1fa62228443c655a3a87bab8ffdc831b))

- **platform**: Prevent pinned canaries from starving claims
  ([#2513](https://github.com/ditto-assistant/ditto-subnet/pull/2513),
  [`091c21a`](https://github.com/ditto-assistant/ditto-subnet/commit/091c21aaa01ddcabcdc97f41ab8855e1cbafe747))

- **preview**: Print a local dashboard URL that loads through the Vite proxy
  ([#2500](https://github.com/ditto-assistant/ditto-subnet/pull/2500),
  [`4b1e43c`](https://github.com/ditto-assistant/ditto-subnet/commit/4b1e43c3511bc8b7981dfb0057ed2c7e92bc3a0a))

- **screener**: Expose bounded L1 verdict failure subcodes
  ([#2514](https://github.com/ditto-assistant/ditto-subnet/pull/2514),
  [`3b101de`](https://github.com/ditto-assistant/ditto-subnet/commit/3b101de2b7e6acb691c9ee0944d9e677895bc531))

- **screener**: Keep pre-reservation inference refusals distinct from a spent allowance
  ([#2220](https://github.com/ditto-assistant/ditto-subnet/pull/2220),
  [`cedfb61`](https://github.com/ditto-assistant/ditto-subnet/commit/cedfb61d782105ee7c4c480aa1ef3065bc754ba7))

- **screener**: Release credential locks on cancelled requests
  ([#2506](https://github.com/ditto-assistant/ditto-subnet/pull/2506),
  [`98f3fd2`](https://github.com/ditto-assistant/ditto-subnet/commit/98f3fd2fc7dfb6ae1ff75927a2e7ba460a5a7ff4))

- **screener**: Respect renewed leases during docker builds
  ([#2504](https://github.com/ditto-assistant/ditto-subnet/pull/2504),
  [`11cc75c`](https://github.com/ditto-assistant/ditto-subnet/commit/11cc75c884b34d90bba77ca447b67a0d8ad70aad))

- **screener**: Run the trusted image as a non-root user
  ([#2354](https://github.com/ditto-assistant/ditto-subnet/pull/2354),
  [`790c0c1`](https://github.com/ditto-assistant/ditto-subnet/commit/790c0c1e468dfdf2d97ba5fc0d00f0f81d38f520))

- **validator**: Let the stack updater unit outlast a full drain and rollback
  ([#2496](https://github.com/ditto-assistant/ditto-subnet/pull/2496),
  [`bfd52e8`](https://github.com/ditto-assistant/ditto-subnet/commit/bfd52e88a09ef0c6b786789018d0bb853da14d7b))

- **validator**: Refuse compose scale and watch on the managed stack
  ([#2498](https://github.com/ditto-assistant/ditto-subnet/pull/2498),
  [`9d78037`](https://github.com/ditto-assistant/ditto-subnet/commit/9d780375a625a2ec86fd13c1474ad41b8891cd03))

- **validator**: Sign transcript uploads before enforcement
  ([#2324](https://github.com/ditto-assistant/ditto-subnet/pull/2324),
  [`6b91b3f`](https://github.com/ditto-assistant/ditto-subnet/commit/6b91b3ffc5dbee383f4547be27dcb716f390d9b1))

### Chores

- **deps**: Bump clap from 4.6.6 to 4.6.7 in /miners/dittobench-coding-starter-kit
  ([#1983](https://github.com/ditto-assistant/ditto-subnet/pull/1983),
  [`5f86003`](https://github.com/ditto-assistant/ditto-subnet/commit/5f86003be79c832940a07468813cfb22bda8ae09))

- **deps**: Bump golang.org/x/text from 0.41.0 to 0.42.0 in /services/dittobench-api
  ([#1980](https://github.com/ditto-assistant/ditto-subnet/pull/1980),
  [`9393622`](https://github.com/ditto-assistant/ditto-subnet/commit/939362216407ec9ef5a571fbb1d822859cc0ba58))

- **deps**: Bump the actions group across 1 directory with 5 updates
  ([#1986](https://github.com/ditto-assistant/ditto-subnet/pull/1986),
  [`9f426a0`](https://github.com/ditto-assistant/ditto-subnet/commit/9f426a09169123fe19d968674624d751582fae12))

- **deps-dev**: Bump @faircopy/astro from 1.15.0 to 1.21.1 in /apps/platform
  ([#2275](https://github.com/ditto-assistant/ditto-subnet/pull/2275),
  [`2c4c2c1`](https://github.com/ditto-assistant/ditto-subnet/commit/2c4c2c125809de823eee05b674b55052b9a42168))


## v0.325.2 (2026-09-28)

### Bug Fixes

- **screener**: Hold and manually release verified v13 court clears
  ([#2484](https://github.com/ditto-assistant/ditto-subnet/pull/2484),
  [`5dbb7be`](https://github.com/ditto-assistant/ditto-subnet/commit/5dbb7be91256ab762f0923d04a3159a8e71168a7))


## v0.325.1 (2026-09-28)

### Bug Fixes

- **platform**: Gate eligibility on all live weight setters
  ([#2512](https://github.com/ditto-assistant/ditto-subnet/pull/2512),
  [`11c1972`](https://github.com/ditto-assistant/ditto-subnet/commit/11c1972e41d60f59e9fca46d3b8c5ef1a81cf7b8))


## v0.325.0 (2026-09-28)

### Chores

- **tests**: Remove retired targon fixture from screener auth test
  ([#2510](https://github.com/ditto-assistant/ditto-subnet/pull/2510),
  [`ed8d94e`](https://github.com/ditto-assistant/ditto-subnet/commit/ed8d94e6a68870142e1b483498fe502d510d7b72))

### Features

- **platform**: Add legacy screener bearer switch
  ([#2413](https://github.com/ditto-assistant/ditto-subnet/pull/2413),
  [`f026b92`](https://github.com/ditto-assistant/ditto-subnet/commit/f026b925e33b6308bd4babe54d6ab74fbd801cc0))


## v0.324.0 (2026-09-28)

### Features

- **platform**: Pin terminal-review emission eligibility
  ([#2507](https://github.com/ditto-assistant/ditto-subnet/pull/2507),
  [`b6fcb9f`](https://github.com/ditto-assistant/ditto-subnet/commit/b6fcb9f706f6b3f3ecd67528fa3a6a1859812870))


## v0.323.1 (2026-09-28)

### Bug Fixes

- **screener**: Retain l2 usage on provider errors
  ([#2509](https://github.com/ditto-assistant/ditto-subnet/pull/2509),
  [`50c2b8d`](https://github.com/ditto-assistant/ditto-subnet/commit/50c2b8d77b3245b405fcc3495f289ce30391aae3))


## v0.323.0 (2026-09-28)

### Bug Fixes

- **platform**: Admit signed v13 inconclusive audits under any reason code and 409 verdict
  constraint violations ([#2482](https://github.com/ditto-assistant/ditto-subnet/pull/2482),
  [`aa7cc2d`](https://github.com/ditto-assistant/ditto-subnet/commit/aa7cc2d25c8089684daeaeb4cfcd9e5c424aa43b))

- **platform**: Renew screening leases on same-stage heartbeats up to a hard attempt lifetime
  ([#2486](https://github.com/ditto-assistant/ditto-subnet/pull/2486),
  [`02bd007`](https://github.com/ditto-assistant/ditto-subnet/commit/02bd0074c89e79f9c4b525986e86f9901d929c46))

- **platform**: Run screening lease sweeps before claim short-circuits and on controller capacity
  heartbeats ([#2487](https://github.com/ditto-assistant/ditto-subnet/pull/2487),
  [`fd2f35a`](https://github.com/ditto-assistant/ditto-subnet/commit/fd2f35a917738058220223a477f01e9d834c5833))

### Features

- **platform**: Add opt-in public rate limit
  ([#2412](https://github.com/ditto-assistant/ditto-subnet/pull/2412),
  [`f603032`](https://github.com/ditto-assistant/ditto-subnet/commit/f603032dc3798ecf6eb25af87f29ee21be5180c4))


## v0.322.1 (2026-09-28)

### Bug Fixes

- **platform**: Label expired screening leases
  ([#2411](https://github.com/ditto-assistant/ditto-subnet/pull/2411),
  [`396994a`](https://github.com/ditto-assistant/ditto-subnet/commit/396994a614e29758a1ca34c4d16666f170e225db))


## v0.322.0 (2026-09-28)

### Bug Fixes

- **infra**: Discover managed GCP zones and guard empty groups
  ([#2408](https://github.com/ditto-assistant/ditto-subnet/pull/2408),
  [`d11fc1d`](https://github.com/ditto-assistant/ditto-subnet/commit/d11fc1d38747ea4257f8b4161cbd8943ceff682c))

- **infra**: Make screener role safe in check mode
  ([#2410](https://github.com/ditto-assistant/ditto-subnet/pull/2410),
  [`b5f8248`](https://github.com/ditto-assistant/ditto-subnet/commit/b5f8248fb9d632b5c53c591db7ec45beb096dc9e))

- **infra**: Stage screener checkout migrations
  ([#2407](https://github.com/ditto-assistant/ditto-subnet/pull/2407),
  [`a4ddd48`](https://github.com/ditto-assistant/ditto-subnet/commit/a4ddd487d38aa8a5e35a9979efbc68b8d1b80fd1))

### Chores

- **tests**: Guard capacity controller IAM scope
  ([#2406](https://github.com/ditto-assistant/ditto-subnet/pull/2406),
  [`7ff76b0`](https://github.com/ditto-assistant/ditto-subnet/commit/7ff76b0f35d9dc7bb2959adeadd77e12ddd23b10))

### Documentation

- **platform**: Publish inference request field contract
  ([#2409](https://github.com/ditto-assistant/ditto-subnet/pull/2409),
  [`65abff9`](https://github.com/ditto-assistant/ditto-subnet/commit/65abff962261c249556543489c4609cb3ba6bcb6))

### Features

- **platform**: Add validator capacity telemetry
  ([#2414](https://github.com/ditto-assistant/ditto-subnet/pull/2414),
  [`18ae969`](https://github.com/ditto-assistant/ditto-subnet/commit/18ae96951b0f657f6fabbaf67009addd62b8e55f))


## v0.321.10 (2026-09-28)

### Bug Fixes

- **screener**: Classify L2 provider HTTP request failures
  ([#2505](https://github.com/ditto-assistant/ditto-subnet/pull/2505),
  [`a01ef6d`](https://github.com/ditto-assistant/ditto-subnet/commit/a01ef6d6635483d2743b173ecd20c611479c212b))


## v0.321.9 (2026-09-28)

### Bug Fixes

- **screener**: Preserve zero admission through failover
  ([#2483](https://github.com/ditto-assistant/ditto-subnet/pull/2483),
  [`1427d6b`](https://github.com/ditto-assistant/ditto-subnet/commit/1427d6b59944503280f8a820187753849a11a5f4))

- **starter**: Preserve wire prompt and model tool calls
  ([#2503](https://github.com/ditto-assistant/ditto-subnet/pull/2503),
  [`5c295fb`](https://github.com/ditto-assistant/ditto-subnet/commit/5c295fb7139baa40d958c237be6b5b10acb11724))

### Chores

- **tests**: Prove zero admission blocks infrastructure retries
  ([#2485](https://github.com/ditto-assistant/ditto-subnet/pull/2485),
  [`027b419`](https://github.com/ditto-assistant/ditto-subnet/commit/027b419215a567452dfa09460bbba966f4063860))


## v0.321.8 (2026-09-28)

### Bug Fixes

- **dashboard**: Rank miners within their eligible tier
  ([#2416](https://github.com/ditto-assistant/ditto-subnet/pull/2416),
  [`b6ab70d`](https://github.com/ditto-assistant/ditto-subnet/commit/b6ab70dba44077efaf8adc4ad49d761fb66a7b6a))

- **screener**: Contain hostile binary analysis failures
  ([#2492](https://github.com/ditto-assistant/ditto-subnet/pull/2492),
  [`363022e`](https://github.com/ditto-assistant/ditto-subnet/commit/363022e53024b1dc19bbc394295f1a803090e04f))

- **screener**: Count v13 terminal verdicts in diagnostics
  ([#2491](https://github.com/ditto-assistant/ditto-subnet/pull/2491),
  [`fe8d04a`](https://github.com/ditto-assistant/ditto-subnet/commit/fe8d04abd11b0ac30ceae173d2e1c6d832faec86))

- **screener**: Preserve verdicts when shadow telemetry fails
  ([#2493](https://github.com/ditto-assistant/ditto-subnet/pull/2493),
  [`c3b2b15`](https://github.com/ditto-assistant/ditto-subnet/commit/c3b2b153ab2e788107a274da1dcca816d50bc139))

- **upload**: Show retry countdowns and preserve duplicate credits
  ([#2479](https://github.com/ditto-assistant/ditto-subnet/pull/2479),
  [`5ecf44f`](https://github.com/ditto-assistant/ditto-subnet/commit/5ecf44f8029b49ad1f7d5d56506857654a8150dc))


## v0.321.7 (2026-09-28)

### Bug Fixes

- **screener**: Accept the provenance-matched starter model in L2 search
  ([#2480](https://github.com/ditto-assistant/ditto-subnet/pull/2480),
  [`a15f028`](https://github.com/ditto-assistant/ditto-subnet/commit/a15f0289fec710c86e9163d94e19016e07cf932e))

- **screener**: Return bounded L2 analyzer failures as observations
  ([#2481](https://github.com/ditto-assistant/ditto-subnet/pull/2481),
  [`c521b38`](https://github.com/ditto-assistant/ditto-subnet/commit/c521b38d661c81a2c4f98d6dfaca976c5a7e5ef9))


## v0.321.6 (2026-09-28)

### Bug Fixes

- **platform**: Match worker source-review manifest digest
  ([#2489](https://github.com/ditto-assistant/ditto-subnet/pull/2489),
  [`1911311`](https://github.com/ditto-assistant/ditto-subnet/commit/19113116e9a99983c2e800274bab3123aaff6674))


## v0.321.5 (2026-09-27)

### Bug Fixes

- **screener**: Require provenance for large starter model
  ([#2476](https://github.com/ditto-assistant/ditto-subnet/pull/2476),
  [`944b772`](https://github.com/ditto-assistant/ditto-subnet/commit/944b7722f71ffc79d8a923242997236c5a29fbfe))


## v0.321.4 (2026-09-27)

### Bug Fixes

- **screener**: Require observed model usage in control
  ([#2475](https://github.com/ditto-assistant/ditto-subnet/pull/2475),
  [`c3940e9`](https://github.com/ditto-assistant/ditto-subnet/commit/c3940e962e5011b761b286f7031decd45fe04491))

### Chores

- **screener**: Add transparent v13 review control
  ([#2441](https://github.com/ditto-assistant/ditto-subnet/pull/2441),
  [`cffdf60`](https://github.com/ditto-assistant/ditto-subnet/commit/cffdf60571f8384ed1166219c73a5954c9e304bb))


## v0.321.3 (2026-09-27)

### Bug Fixes

- **platform**: Accept enforced source-only canary reports
  ([#2439](https://github.com/ditto-assistant/ditto-subnet/pull/2439),
  [`d238c6e`](https://github.com/ditto-assistant/ditto-subnet/commit/d238c6e5387ab607ac248bb48ce0a77447bbb6d4))


## v0.321.2 (2026-09-27)

### Bug Fixes

- **screener**: Preview enforced source decision in canaries
  ([#2438](https://github.com/ditto-assistant/ditto-subnet/pull/2438),
  [`e3f2f17`](https://github.com/ditto-assistant/ditto-subnet/commit/e3f2f171ce0ff56cd767d5895dc24233cf3942ea))


## v0.321.1 (2026-09-27)

### Bug Fixes

- **screener**: Ground provider review in scorer contract
  ([#2437](https://github.com/ditto-assistant/ditto-subnet/pull/2437),
  [`209a12d`](https://github.com/ditto-assistant/ditto-subnet/commit/209a12d0e75b20e9c367ef24f79e75a3f72e6189))


## v0.321.0 (2026-09-27)

### Features

- **screener**: Make private runtime challenge targeted
  ([`429f02d`](https://github.com/ditto-assistant/ditto-subnet/commit/429f02da9898160227e83b54c63a93cb3c6f8c28))

- **screener**: Use language-neutral source review tools
  ([`1fb8f60`](https://github.com/ditto-assistant/ditto-subnet/commit/1fb8f602600529513ae11d35592eb800fff9a245))


## v0.320.0 (2026-09-27)

### Chores

- **screener**: Retire stale Targon operator guidance
  ([#2436](https://github.com/ditto-assistant/ditto-subnet/pull/2436),
  [`55f1aba`](https://github.com/ditto-assistant/ditto-subnet/commit/55f1aba965b7bbbb81e6b9c9120d56affd1a156d))

### Features

- **screener**: Broker bounded source-navigation shell
  ([`201ce84`](https://github.com/ditto-assistant/ditto-subnet/commit/201ce84a3ae4281082794b81b48cc703ec852467))


## v0.319.13 (2026-09-27)

### Bug Fixes

- **screener**: Remove retired fleet lane unit
  ([#2435](https://github.com/ditto-assistant/ditto-subnet/pull/2435),
  [`dea7bef`](https://github.com/ditto-assistant/ditto-subnet/commit/dea7befea1a41b04e9508bb414d9ea15d9adc114))


## v0.319.12 (2026-09-27)

### Bug Fixes

- **screener**: Fail retired one-shot fleet jobs closed
  ([#2434](https://github.com/ditto-assistant/ditto-subnet/pull/2434),
  [`57bd44f`](https://github.com/ditto-assistant/ditto-subnet/commit/57bd44f3b0b34d1776b7694b452b26c95629e20b))

### Refactoring

- **screener**: Retire producerless fleet job executor
  ([#2433](https://github.com/ditto-assistant/ditto-subnet/pull/2433),
  [`6dd4adb`](https://github.com/ditto-assistant/ditto-subnet/commit/6dd4adb6d03fcf3d6a4c33ad7181cb00ed6b3ddc))


## v0.319.11 (2026-09-27)

### Bug Fixes

- **screener**: Accept retired controller unit flags during rollout
  ([#2432](https://github.com/ditto-assistant/ditto-subnet/pull/2432),
  [`0de0dc7`](https://github.com/ditto-assistant/ditto-subnet/commit/0de0dc767744b0023c21e3a617589f824eb9050e))


## v0.319.10 (2026-09-27)

### Bug Fixes

- **screener**: Unblock orchestrator release lint
  ([#2431](https://github.com/ditto-assistant/ditto-subnet/pull/2431),
  [`05f221b`](https://github.com/ditto-assistant/ditto-subnet/commit/05f221bb1b93565a0c4ccdc54a1f451782b9f510))

- **screener**: Unblock Targon retirement release
  ([#2430](https://github.com/ditto-assistant/ditto-subnet/pull/2430),
  [`2ae122c`](https://github.com/ditto-assistant/ditto-subnet/commit/2ae122cdc0efc7f6ee3479becc7efec835599001))

### Refactoring

- **screener**: Retire Targon screening paths
  ([#2357](https://github.com/ditto-assistant/ditto-subnet/pull/2357),
  [`69c80f6`](https://github.com/ditto-assistant/ditto-subnet/commit/69c80f67df25161444bc4054553cc7f5c8c31d3e))


## v0.319.9 (2026-09-27)

### Bug Fixes

- **screener**: Give truthful repeated-note feedback
  ([#2424](https://github.com/ditto-assistant/ditto-subnet/pull/2424),
  [`6eb6b86`](https://github.com/ditto-assistant/ditto-subnet/commit/6eb6b867fdc72b97fbeeeeee729586cc25fd543d))


## v0.319.8 (2026-09-27)

### Bug Fixes

- **screener**: Retain distinct L1 concerns at ledger cap
  ([#2423](https://github.com/ditto-assistant/ditto-subnet/pull/2423),
  [`2296153`](https://github.com/ditto-assistant/ditto-subnet/commit/2296153fd8ebb044cf3f1a4714c88c042b7d7242))


## v0.319.7 (2026-09-27)

### Bug Fixes

- **screener**: Require offered catalog witness for I7 ID holds
  ([#2422](https://github.com/ditto-assistant/ditto-subnet/pull/2422),
  [`2b2d681`](https://github.com/ditto-assistant/ditto-subnet/commit/2b2d68146ba34486ba43229e6c9e98e5a077fbc6))


## v0.319.6 (2026-09-27)

### Bug Fixes

- **screener**: Expose scorer attention locations in canaries
  ([#2421](https://github.com/ditto-assistant/ditto-subnet/pull/2421),
  [`aa711a1`](https://github.com/ditto-assistant/ditto-subnet/commit/aa711a1aae1a06b35bf3c3cbdeb89905117fdd5f))


## v0.319.5 (2026-09-27)

### Bug Fixes

- **screener**: Expose L1 failure audit in report-only canaries
  ([#2404](https://github.com/ditto-assistant/ditto-subnet/pull/2404),
  [`3ef92b0`](https://github.com/ditto-assistant/ditto-subnet/commit/3ef92b01a739187fa1b3af8a93c4544313d022c0))


## v0.319.4 (2026-09-27)

### Bug Fixes

- **screener**: Include L1 evidence in source-only canary reports
  ([#2402](https://github.com/ditto-assistant/ditto-subnet/pull/2402),
  [`3accc90`](https://github.com/ditto-assistant/ditto-subnet/commit/3accc908dd17e0194a0f24771abad9f2af783b6e))


## v0.319.3 (2026-09-27)

### Bug Fixes

- **screener**: Honor cited L2 resolution of low L1 leads
  ([#2400](https://github.com/ditto-assistant/ditto-subnet/pull/2400),
  [`7957d66`](https://github.com/ditto-assistant/ditto-subnet/commit/7957d66c3f00fa69a82e03fc1b4b80633733ca9a))


## v0.319.2 (2026-09-26)

### Bug Fixes

- **screener**: Resolve source leads with cited evidence
  ([#2399](https://github.com/ditto-assistant/ditto-subnet/pull/2399),
  [`03574ac`](https://github.com/ditto-assistant/ditto-subnet/commit/03574ac504c8538b3b8b3b71a002c272beb906f8))


## v0.319.1 (2026-09-26)

### Bug Fixes

- **platform**: Bound parallel report canary claims to healthy workers
  ([`85a17fb`](https://github.com/ditto-assistant/ditto-subnet/commit/85a17fb558e2f9eaa227536182a99c8d7d729759))


## v0.319.0 (2026-09-26)

### Bug Fixes

- **backroom**: Answer expired or malformed MCP consent with 400, not 500
  ([#2385](https://github.com/ditto-assistant/ditto-subnet/pull/2385),
  [`cfc0d80`](https://github.com/ditto-assistant/ditto-subnet/commit/cfc0d80b04782e3cd7189e4f40853b9915c09977))

- **dashboard**: Label leaderboard latency as median per case with the run's own case count
  ([#2335](https://github.com/ditto-assistant/ditto-subnet/pull/2335),
  [`7fa5174`](https://github.com/ditto-assistant/ditto-subnet/commit/7fa5174c4ae34946f547bcfeb16b112dbaffe821))

- **dittobench-api**: Bound the router inclusion probe
  ([#2312](https://github.com/ditto-assistant/ditto-subnet/pull/2312),
  [`4010cb0`](https://github.com/ditto-assistant/ditto-subnet/commit/4010cb06d697f5a9eb838d53356f51f6e54f2b34))

- **dittobench-api**: Evict idle practice rate-limit keys and bucket IPv6 clients by /64
  ([#2333](https://github.com/ditto-assistant/ditto-subnet/pull/2333),
  [`dd579b9`](https://github.com/ditto-assistant/ditto-subnet/commit/dd579b90d4e882f512f8a5af3acd11bef5aeea79))

- **miner-cli**: Check the screener's archive contract before upload
  ([#2372](https://github.com/ditto-assistant/ditto-subnet/pull/2372),
  [`20da037`](https://github.com/ditto-assistant/ditto-subnet/commit/20da037b4d447d5c5cf3e212d9a240a72e143d84))

- **miner-cli**: Let logout clear a session the server already invalidated
  ([#2376](https://github.com/ditto-assistant/ditto-subnet/pull/2376),
  [`5232cf9`](https://github.com/ditto-assistant/ditto-subnet/commit/5232cf92c551e7841ef4b318f29a856562303080))

- **platform**: Acknowledge exact weight receipt replays and categorize receipt conflicts
  ([#2339](https://github.com/ditto-assistant/ditto-subnet/pull/2339),
  [`cb221c3`](https://github.com/ditto-assistant/ditto-subnet/commit/cb221c31c9ec65eb38e561e5bd93773bc06c16b8))

- **platform**: Answer a concurrent duplicate owner link with 409, not 500
  ([#2392](https://github.com/ditto-assistant/ditto-subnet/pull/2392),
  [`286a2a3`](https://github.com/ditto-assistant/ditto-subnet/commit/286a2a3f2d658dd49679ef096d8145e6427adc41))

- **platform**: Keep miner-avatar validation errors generic
  ([#2388](https://github.com/ditto-assistant/ditto-subnet/pull/2388),
  [`b5739c9`](https://github.com/ditto-assistant/ditto-subnet/commit/b5739c9754e5bd6a5649c23e647d6f5f77519fce))

- **platform**: Keep owners' reserved names on ledger epochs and the bench timeline
  ([#2391](https://github.com/ditto-assistant/ditto-subnet/pull/2391),
  [`07f1263`](https://github.com/ditto-assistant/ditto-subnet/commit/07f12633d4ec0beb79fb8d49ed7041b103dd0af1))

- **platform**: Keep public transcript mirrors off until quorum and an operator setting
  ([#2204](https://github.com/ditto-assistant/ditto-subnet/pull/2204),
  [`77be9e0`](https://github.com/ditto-assistant/ditto-subnet/commit/77be9e0eb9b7d62dcffa476c4abac6607e058d18))

- **platform**: Let an unready worker claim canaries behind a full-runtime row
  ([#2352](https://github.com/ditto-assistant/ditto-subnet/pull/2352),
  [`522e097`](https://github.com/ditto-assistant/ditto-subnet/commit/522e0976633e4b8b69a0d7cce52245ccd246109b))

- **platform**: Merge the screening-search and transcript-mirror alembic heads
  ([#2387](https://github.com/ditto-assistant/ditto-subnet/pull/2387),
  [`2d38acc`](https://github.com/ditto-assistant/ditto-subnet/commit/2d38acc30214c959718502d5a84aaaf0b8e6b009))

- **platform**: Persist sanitized inference admission rejections
  ([#2213](https://github.com/ditto-assistant/ditto-subnet/pull/2213),
  [`851624c`](https://github.com/ditto-assistant/ditto-subnet/commit/851624c87498eecdc8594dbfbd12e788dc3a767f))

- **platform**: Post the Ditto link accept token in the form body, lock the attempt row, and derive
  cookie Secure from the redirect URL
  ([#2342](https://github.com/ditto-assistant/ditto-subnet/pull/2342),
  [`b638137`](https://github.com/ditto-assistant/ditto-subnet/commit/b638137e6dbde74e2a63296fc7f81567882bff09))

- **platform**: Publish the neutral bench v7+ quality-only token multiplier instead of null
  ([#2337](https://github.com/ditto-assistant/ditto-subnet/pull/2337),
  [`10d51a9`](https://github.com/ditto-assistant/ditto-subnet/commit/10d51a9e863c777512c834f830977d5a89586ff3))

- **platform**: Reject unsafe archives before upload storage
  ([#2228](https://github.com/ditto-assistant/ditto-subnet/pull/2228),
  [`b87e1f1`](https://github.com/ditto-assistant/ditto-subnet/commit/b87e1f154c02c477e17f0ce1f8e3cb24bd311e6a))

- **platform**: Report a hotkey ban on the agent status endpoint
  ([#2393](https://github.com/ditto-assistant/ditto-subnet/pull/2393),
  [`a7f6f56`](https://github.com/ditto-assistant/ditto-subnet/commit/a7f6f565aded680eb6cad06f6e6de05431d09f3a))

- **platform**: Report queued score replacements consistently with their request identity and block
  reason ([#2341](https://github.com/ditto-assistant/ditto-subnet/pull/2341),
  [`df7c52a`](https://github.com/ditto-assistant/ditto-subnet/commit/df7c52a4f60f451b6e87837840e10fd5beeb84bf))

- **platform**: Wait for provider recovery before retrying
  ([#2120](https://github.com/ditto-assistant/ditto-subnet/pull/2120),
  [`888a609`](https://github.com/ditto-assistant/ditto-subnet/commit/888a60965d7877966f50477ffdc9db95ce55d88b))

- **platform,backroom**: Report the GM route's compounded quote impact
  ([#2367](https://github.com/ditto-assistant/ditto-subnet/pull/2367),
  [`b6692e4`](https://github.com/ditto-assistant/ditto-subnet/commit/b6692e4e9fb58f226e53f173133196f811f29432))

- **screener**: Align report canary leases with review timeout
  ([#2386](https://github.com/ditto-assistant/ditto-subnet/pull/2386),
  [`be8d9af`](https://github.com/ditto-assistant/ditto-subnet/commit/be8d9af94e533fc3e55480aa7e43cd0f0df60865))

- **screener**: Bound fleet release drain to the active lease
  ([#2287](https://github.com/ditto-assistant/ditto-subnet/pull/2287),
  [`96eb0a9`](https://github.com/ditto-assistant/ditto-subnet/commit/96eb0a913f100e3dd6d74bb643cb680501c7010f))

- **screener**: Carry failure_subcode through every L2/L3 trajectory failure
  ([#2347](https://github.com/ditto-assistant/ditto-subnet/pull/2347),
  [`0ebeef3`](https://github.com/ditto-assistant/ditto-subnet/commit/0ebeef327f9186a11e1efe2914f791931b1a437d))

- **screener**: Scale L2 turn timeout and certify direct clears for the configured model
  ([`950b0be`](https://github.com/ditto-assistant/ditto-subnet/commit/950b0be5769fd9aa569c22050ba10e734fd83b7f))

- **starter**: Exclude development skills from submission archives
  ([#2395](https://github.com/ditto-assistant/ditto-subnet/pull/2395),
  [`3aed2a4`](https://github.com/ditto-assistant/ditto-subnet/commit/3aed2a4a085d9ff486900f006cc619d3ede10a57))

- **starter-kit**: Keep bounded answer matching on UTF-8 character boundaries
  ([#2379](https://github.com/ditto-assistant/ditto-subnet/pull/2379),
  [`9932f25`](https://github.com/ditto-assistant/ditto-subnet/commit/9932f25455ab1632d642c53fb06f9aeab2ae0bd0))

- **treasury**: Let the in-memory signer wallet pass the SDK unlock
  ([#2345](https://github.com/ditto-assistant/ditto-subnet/pull/2345),
  [`cdf3abf`](https://github.com/ditto-assistant/ditto-subnet/commit/cdf3abf35ff75667243fc14a772d9240e61553c3))

- **validator**: Derive the LongMem capacity when compose leaves it unset
  ([#2374](https://github.com/ditto-assistant/ditto-subnet/pull/2374),
  [`9bff0d2`](https://github.com/ditto-assistant/ditto-subnet/commit/9bff0d2d470cb72ab9b7889288cd790a50a7dfbc))

- **validator**: Send the scorer control token on every scoring control-plane call
  ([#2334](https://github.com/ditto-assistant/ditto-subnet/pull/2334),
  [`10b297f`](https://github.com/ditto-assistant/ditto-subnet/commit/10b297f7e512727fea8019aef868c96fb4ef1ca6))

### Build System

- **dittobench-api**: Digest-pin every released and deployed image base
  ([#2318](https://github.com/ditto-assistant/ditto-subnet/pull/2318),
  [`6f08309`](https://github.com/ditto-assistant/ditto-subnet/commit/6f08309c1075bb9bbee54731da66ff41e1aa94ad))

### Chores

- Ignore every env-file variant and private key or certificate bundle
  ([#2313](https://github.com/ditto-assistant/ditto-subnet/pull/2313),
  [`3d252cd`](https://github.com/ditto-assistant/ditto-subnet/commit/3d252cdc93a9c8a5a6d6c147c762d4dde0963b32))

- **tests**: Cover v467 collector archive recovery
  ([#2234](https://github.com/ditto-assistant/ditto-subnet/pull/2234),
  [`961e27a`](https://github.com/ditto-assistant/ditto-subnet/commit/961e27af4adc7a897cdb43276a1e9e07c911e05f))

- **tests**: Pin Platform's KOTH projection constants to the validator fold
  ([#2369](https://github.com/ditto-assistant/ditto-subnet/pull/2369),
  [`c69a762`](https://github.com/ditto-assistant/ditto-subnet/commit/c69a76281ee702463a387f7c0b5fb1b1b6e2c145))

### Documentation

- **dittobench-api**: Match the README to the served bench versions and routes
  ([#2363](https://github.com/ditto-assistant/ditto-subnet/pull/2363),
  [`c76dcec`](https://github.com/ditto-assistant/ditto-subnet/commit/c76dcec595ec67993c6dc07f8f25ebb6c2174982))

- **infra**: Stop describing the validator GitHub token as a BuildKit build secret
  ([#2314](https://github.com/ditto-assistant/ditto-subnet/pull/2314),
  [`db5e61f`](https://github.com/ditto-assistant/ditto-subnet/commit/db5e61fa000e73d071db4a411b482494353c9541))

- **miner-cli**: Point upload contract references at the Platform endpoint
  ([#2364](https://github.com/ditto-assistant/ditto-subnet/pull/2364),
  [`634e0b5`](https://github.com/ditto-assistant/ditto-subnet/commit/634e0b58d164fe77b49a2425a1a7567ffb242fd9))

- **platform**: Describe the shipped scoring/admin routes and artifact auth
  ([#2365](https://github.com/ditto-assistant/ditto-subnet/pull/2365),
  [`75f57b5`](https://github.com/ditto-assistant/ditto-subnet/commit/75f57b569ea8f9fcbcde809302553ea8dd67e225))

- **validator**: Describe the actual heartbeat cadence and capacity narrowing
  ([#2362](https://github.com/ditto-assistant/ditto-subnet/pull/2362),
  [`cf34457`](https://github.com/ditto-assistant/ditto-subnet/commit/cf3445753ca9781d9bd3f3cc40d1418cfadf9e9d))

### Features

- **platform**: Add read-only outlier escalation dry-run replay over the scored ledger
  ([#2340](https://github.com/ditto-assistant/ditto-subnet/pull/2340),
  [`f12bb31`](https://github.com/ditto-assistant/ditto-subnet/commit/f12bb3194a2d0bad5ae022fc02aaabe4e4971fd8))

- **platform**: Attest report-only historical source replays
  ([`dac9e9c`](https://github.com/ditto-assistant/ditto-subnet/commit/dac9e9c0dacb1ad3f729890580f5ffdb0983d4e5))

- **platform**: Expose per-case v13 claim provenance to Backroom operators
  ([#2319](https://github.com/ditto-assistant/ditto-subnet/pull/2319),
  [`d3b8bd2`](https://github.com/ditto-assistant/ditto-subnet/commit/d3b8bd29f3a6ab67515e65c3088ff17f03274863))

- **platform**: Publish signed moderation audit records
  ([#2225](https://github.com/ditto-assistant/ditto-subnet/pull/2225),
  [`e9f4486`](https://github.com/ditto-assistant/ditto-subnet/commit/e9f44866195313cd05f518e3fb04024b683c1a51))

- **platform**: Publish whether a parked submission is held or terminal
  ([#2085](https://github.com/ditto-assistant/ditto-subnet/pull/2085),
  [`edaaeca`](https://github.com/ditto-assistant/ditto-subnet/commit/edaaecaa5067d1ebd425e03f9616124fd3340607))

- **platform**: Report five-minute upstream 429 bursts under local headroom with affected tickets
  ([#2336](https://github.com/ditto-assistant/ditto-subnet/pull/2336),
  [`993c941`](https://github.com/ditto-assistant/ditto-subnet/commit/993c941b9a9add8fb0e6e8b4d77c5efafecec5f8))

- **platform**: Show the evidenced admission lane on the public pipeline
  ([#2338](https://github.com/ditto-assistant/ditto-subnet/pull/2338),
  [`26513da`](https://github.com/ditto-assistant/ditto-subnet/commit/26513dad996693baad6647c42a478dc3a2422c3e))

- **platform,backroom**: Server-side search filters for screening submissions
  ([#2256](https://github.com/ditto-assistant/ditto-subnet/pull/2256),
  [`3d645de`](https://github.com/ditto-assistant/ditto-subnet/commit/3d645de7200d012852158eb9458fd7193f8e82e6))

### Testing

- **platform**: Keep worker loggers enabled after the in-process template migration
  ([#2308](https://github.com/ditto-assistant/ditto-subnet/pull/2308),
  [`79ba505`](https://github.com/ditto-assistant/ditto-subnet/commit/79ba505c6bc2d338ceb550b9033cdc779bc5d588))


## v0.318.7 (2026-09-26)

### Bug Fixes

- **screener**: Bound A/B signal in scorer flow analyzer
  ([#2377](https://github.com/ditto-assistant/ditto-subnet/pull/2377),
  [`a6bd0c4`](https://github.com/ditto-assistant/ditto-subnet/commit/a6bd0c4c76f9d9e04af65d1bc6ec01e393108a1e))


## v0.318.6 (2026-09-26)

### Bug Fixes

- **backroom**: Expose exact canary scheduling guards
  ([#2378](https://github.com/ditto-assistant/ditto-subnet/pull/2378),
  [`f828fcc`](https://github.com/ditto-assistant/ditto-subnet/commit/f828fcc2a743783b0d1f73a02ebeda740022bd6a))


## v0.318.5 (2026-09-26)

### Bug Fixes

- **screener**: Allow longer bounded L1 model turns
  ([#2371](https://github.com/ditto-assistant/ditto-subnet/pull/2371),
  [`ab723dd`](https://github.com/ditto-assistant/ditto-subnet/commit/ab723dd6c09590cba2161948bec3394f7bb15cd5))


## v0.318.4 (2026-09-26)

### Bug Fixes

- **screener**: Certify resolved L1 leads with complete L2 dossier
  ([#2361](https://github.com/ditto-assistant/ditto-subnet/pull/2361),
  [`e02bcf8`](https://github.com/ditto-assistant/ditto-subnet/commit/e02bcf888083388c6b6888b7d5cdac5748387c20))


## v0.318.3 (2026-09-26)

### Bug Fixes

- **screener**: Guard v13 clearance with L3 disabled
  ([#2358](https://github.com/ditto-assistant/ditto-subnet/pull/2358),
  [`c702429`](https://github.com/ditto-assistant/ditto-subnet/commit/c702429d7ac2786dcc1e47068f372544863b2ca7))

- **screener**: Preview enforced v13 clearance in report canaries
  ([#2359](https://github.com/ditto-assistant/ditto-subnet/pull/2359),
  [`5899f2c`](https://github.com/ditto-assistant/ditto-subnet/commit/5899f2c52c5abec006927ae4043a8da3df0af0b3))


## v0.318.2 (2026-09-26)

### Bug Fixes

- **screener**: Expose bounded L3 tool failure subtype
  ([#2355](https://github.com/ditto-assistant/ditto-subnet/pull/2355),
  [`a2a6d2b`](https://github.com/ditto-assistant/ditto-subnet/commit/a2a6d2b572aaa89e733622015a8a856e3f4d3855))


## v0.318.1 (2026-09-26)

### Bug Fixes

- **screener**: Align v13 prompts and repair invalid verdicts
  ([#2349](https://github.com/ditto-assistant/ditto-subnet/pull/2349),
  [`eda0d59`](https://github.com/ditto-assistant/ditto-subnet/commit/eda0d59187b5973b82fa14012f656b88d4d5a461))

- **screener**: Correct no-tool adjudicator turns
  ([#2350](https://github.com/ditto-assistant/ditto-subnet/pull/2350),
  [`b9e6298`](https://github.com/ditto-assistant/ditto-subnet/commit/b9e6298d9f7f5e3f45d9337944ac2d811081ab9c))


## v0.318.0 (2026-09-26)

### Features

- **screener**: Add isolated full-runtime report canaries
  ([#2343](https://github.com/ditto-assistant/ditto-subnet/pull/2343),
  [`60de114`](https://github.com/ditto-assistant/ditto-subnet/commit/60de114f4511ec8aa9e8571f038afc453a5c87ef))


## v0.317.1 (2026-09-25)

### Bug Fixes

- **screener**: Preserve external tools and complete L3 review
  ([#2322](https://github.com/ditto-assistant/ditto-subnet/pull/2322),
  [`ab8741f`](https://github.com/ditto-assistant/ditto-subnet/commit/ab8741ff38623621fb06bebaba3b669024a5a92e))


## v0.317.0 (2026-09-25)

### Bug Fixes

- **screener**: Expose bounded L3 inconclusive canary audit
  ([#2332](https://github.com/ditto-assistant/ditto-subnet/pull/2332),
  [`1074cd0`](https://github.com/ditto-assistant/ditto-subnet/commit/1074cd0e1ea08987420a1194299c16b4bf8df8c8))

### Features

- **platform**: Add public treasury receipt activity feed
  ([#2328](https://github.com/ditto-assistant/ditto-subnet/pull/2328),
  [`39713e2`](https://github.com/ditto-assistant/ditto-subnet/commit/39713e2e1cce266143f6e94d7ce339000d599312))


## v0.316.0 (2026-09-25)

### Features

- Prepare isolated treasury planner and key verification
  ([#2325](https://github.com/ditto-assistant/ditto-subnet/pull/2325),
  [`a6b0b23`](https://github.com/ditto-assistant/ditto-subnet/commit/a6b0b23cd9d7bb49dd91a84209421876893fb9f2))

- **treasury**: Add durable bounded payment execution
  ([#2320](https://github.com/ditto-assistant/ditto-subnet/pull/2320),
  [`770c38a`](https://github.com/ditto-assistant/ditto-subnet/commit/770c38a524edc2702092f1bfb9cfbd93e5d05a6e))

- **treasury**: Add isolated signer and dry-run tooling
  ([#2316](https://github.com/ditto-assistant/ditto-subnet/pull/2316),
  [`3234e95`](https://github.com/ditto-assistant/ditto-subnet/commit/3234e95a5854b8adf817497f550e39c57b8ab8c4))

- **treasury**: Add shadow allocation and quote controls
  ([#2315](https://github.com/ditto-assistant/ditto-subnet/pull/2315),
  [`c23d57a`](https://github.com/ditto-assistant/ditto-subnet/commit/c23d57a6210703068d6baaf259bb14a991fe480e))

- **treasury**: Schedule bounded GM credit requests
  ([#2321](https://github.com/ditto-assistant/ditto-subnet/pull/2321),
  [`28de327`](https://github.com/ditto-assistant/ditto-subnet/commit/28de327bf72ef6bc148d4043d21e2a15a3daab68))


## v0.315.1 (2026-09-25)

### Bug Fixes

- **screener**: Report L3 model tool contract subtype
  ([#2323](https://github.com/ditto-assistant/ditto-subnet/pull/2323),
  [`406bfa9`](https://github.com/ditto-assistant/ditto-subnet/commit/406bfa9e747f0dfb1f8b1096998f918e1a062fdb))


## v0.315.0 (2026-09-25)

### Features

- **screener**: Add report-only v14 generator template leads
  ([#2310](https://github.com/ditto-assistant/ditto-subnet/pull/2310),
  [`19dd961`](https://github.com/ditto-assistant/ditto-subnet/commit/19dd961a557067f855bc88df0e51aff4afc40441))


## v0.314.1 (2026-09-25)

### Bug Fixes

- **screener**: Bind scorer slot rewrites to I4
  ([#2306](https://github.com/ditto-assistant/ditto-subnet/pull/2306),
  [`571caf4`](https://github.com/ditto-assistant/ditto-subnet/commit/571caf4c83e13117cb63186000939bb96344509b))


## v0.314.0 (2026-09-25)

### Features

- **platform**: Expose the outlier escalation posture and activity to Backroom
  ([#2303](https://github.com/ditto-assistant/ditto-subnet/pull/2303),
  [`b70b5df`](https://github.com/ditto-assistant/ditto-subnet/commit/b70b5df011f050f1bb245f66045c85ccf4e55999))


## v0.313.4 (2026-09-25)

### Bug Fixes

- **validator**: Cancel the scorer run when a poll fails
  ([#2302](https://github.com/ditto-assistant/ditto-subnet/pull/2302),
  [`cecf680`](https://github.com/ditto-assistant/ditto-subnet/commit/cecf680c2c941c1575b28b1e14c41a90b809b326))

### Documentation

- Clarify local dev quickstart scope
  ([#2091](https://github.com/ditto-assistant/ditto-subnet/pull/2091),
  [`5e4d9c4`](https://github.com/ditto-assistant/ditto-subnet/commit/5e4d9c4e5e0ac57d47af04cf857b113f30e5dbd8))


## v0.313.3 (2026-09-25)

### Bug Fixes

- **backroom**: Expose L2 canary lease expiry
  ([#2296](https://github.com/ditto-assistant/ditto-subnet/pull/2296),
  [`fc9b687`](https://github.com/ditto-assistant/ditto-subnet/commit/fc9b687384bd98967d83170bbdd2ed2bf9063749))

- **datagen**: Keep ordinary English out of v8 answer pools
  ([#2222](https://github.com/ditto-assistant/ditto-subnet/pull/2222),
  [`4629325`](https://github.com/ditto-assistant/ditto-subnet/commit/4629325612a250c2519dc16624ee980956f2f786))

- **platform**: Count every compared file in the baseline diff and report what was omitted
  ([#2253](https://github.com/ditto-assistant/ditto-subnet/pull/2253),
  [`0eb6a74`](https://github.com/ditto-assistant/ditto-subnet/commit/0eb6a74d30dd09b71c36d2ee242115180586156c))

- **screener**: Align bootstrap defaults with GPT-6 review
  ([#2299](https://github.com/ditto-assistant/ditto-subnet/pull/2299),
  [`e78b631`](https://github.com/ditto-assistant/ditto-subnet/commit/e78b631112aaba345271fb8547c8ecd8355fd66f))

- **screener**: Ignore quoted source when classifying build infrastructure failures
  ([#2298](https://github.com/ditto-assistant/ditto-subnet/pull/2298),
  [`f462b85`](https://github.com/ditto-assistant/ditto-subnet/commit/f462b85aa99319f7fd41b1070398917e6389e9a2))


## v0.313.2 (2026-09-25)

### Bug Fixes

- **dittobench**: Accept Docker 29 capability names in the executor policy check
  ([#1926](https://github.com/ditto-assistant/ditto-subnet/pull/1926),
  [`e9cbe05`](https://github.com/ditto-assistant/ditto-subnet/commit/e9cbe058280ff7caf32ef51b51627fd06e3131c4))

- **screener**: Require L1 evidence coverage in L2 feedback
  ([#2297](https://github.com/ditto-assistant/ditto-subnet/pull/2297),
  [`32554be`](https://github.com/ditto-assistant/ditto-subnet/commit/32554be40475489440be8b1f206526ca3ad1ed63))

- **screener**: Treat lost BuildKit sessions as retryable infrastructure
  ([#2293](https://github.com/ditto-assistant/ditto-subnet/pull/2293),
  [`e77efd6`](https://github.com/ditto-assistant/ditto-subnet/commit/e77efd6442995d7b0b10aa65c76a2115aa42c904))


## v0.313.1 (2026-09-25)

### Bug Fixes

- **platform**: Require every screener verdict to name the caller's claimed attempt
  ([#2208](https://github.com/ditto-assistant/ditto-subnet/pull/2208),
  [`847a87b`](https://github.com/ditto-assistant/ditto-subnet/commit/847a87b03c0bec3be30b01853ff5bf358760a135))

- **platform**: Stop recommending quorum retries into a parked provider outage
  ([#2090](https://github.com/ditto-assistant/ditto-subnet/pull/2090),
  [`c9f43f7`](https://github.com/ditto-assistant/ditto-subnet/commit/c9f43f7da2e1e116e52df576ef94f54bec99ce77))

- **platform,dashboard**: Show why a submission is in deferred source review and that no finding was
  made ([#2257](https://github.com/ditto-assistant/ditto-subnet/pull/2257),
  [`4163550`](https://github.com/ditto-assistant/ditto-subnet/commit/41635501925bb398209fe4313d1ec474fae0da8b))


## v0.313.0 (2026-09-25)

### Bug Fixes

- **backroom**: Offer every OAuth access level on MCP consent
  ([#2286](https://github.com/ditto-assistant/ditto-subnet/pull/2286),
  [`2111306`](https://github.com/ditto-assistant/ditto-subnet/commit/21113064032b3f4edca4d79bfe3f7bfdb0dfe5fc))

### Features

- **screener**: Add strict local L1-L3 source replay gate
  ([#2289](https://github.com/ditto-assistant/ditto-subnet/pull/2289),
  [`5ca68bf`](https://github.com/ditto-assistant/ditto-subnet/commit/5ca68bf67f3aa44dab67675f5495da00fdd6f7cd))


## v0.312.0 (2026-09-25)

### Features

- **screener**: Allow GPT-6 reviewer models as opt-in settings
  ([#2294](https://github.com/ditto-assistant/ditto-subnet/pull/2294),
  [`39ead80`](https://github.com/ditto-assistant/ditto-subnet/commit/39ead800ff5a8c7b9e4a98937c06d8b46cb61a5c))


## v0.311.20 (2026-09-25)

### Bug Fixes

- **screener**: Grant the worker the rootless socket only after the daemon is ready
  ([#2212](https://github.com/ditto-assistant/ditto-subnet/pull/2212),
  [`b918967`](https://github.com/ditto-assistant/ditto-subnet/commit/b918967ebc30853142f011034cf906f0c6ad2bf9))


## v0.311.19 (2026-09-25)

### Bug Fixes

- **backroom**: Keep interactive MCP access tokens valid for 24 hours
  ([#2203](https://github.com/ditto-assistant/ditto-subnet/pull/2203),
  [`88693ef`](https://github.com/ditto-assistant/ditto-subnet/commit/88693ef64dbbf3bbc60178f4f3bbd3adf83c5abb))

- **backroom**: Label the capacity success clock as the last GCE fleet read
  ([#2206](https://github.com/ditto-assistant/ditto-subnet/pull/2206),
  [`259556e`](https://github.com/ditto-assistant/ditto-subnet/commit/259556e919115e0f7488bb3853debb1baa442e22))


## v0.311.18 (2026-09-25)

### Bug Fixes

- **infra**: Deny public /metrics and make the Platform proxy denials take effect behind the relay
  pool ([#2214](https://github.com/ditto-assistant/ditto-subnet/pull/2214),
  [`f9e2ccc`](https://github.com/ditto-assistant/ditto-subnet/commit/f9e2cccd5b3cf9d86fdacf0ad15891b162c8854a))

- **validator**: Bind the sandbox Docker daemon API to loopback only
  ([#2207](https://github.com/ditto-assistant/ditto-subnet/pull/2207),
  [`1db16b9`](https://github.com/ditto-assistant/ditto-subnet/commit/1db16b9bf4a7df86f2bbd8d3d62d27c099e4d427))


## v0.311.17 (2026-09-25)

### Bug Fixes

- **platform**: Separate the screening reason code from the operator ruling
  ([#2279](https://github.com/ditto-assistant/ditto-subnet/pull/2279),
  [`14ab026`](https://github.com/ditto-assistant/ditto-subnet/commit/14ab02680777955b79145e749cc51142b5b8c594))

### Documentation

- **dittobench-api**: State that scored runs complete when a harness ignores tool_endpoint
  ([#2282](https://github.com/ditto-assistant/ditto-subnet/pull/2282),
  [`7728902`](https://github.com/ditto-assistant/ditto-subnet/commit/7728902366281dd8902814f4b3c1b3d5197eb43e))


## v0.311.16 (2026-09-25)

### Bug Fixes

- **screener**: Classify L2 submission validation feedback
  ([#2292](https://github.com/ditto-assistant/ditto-subnet/pull/2292),
  [`585d40f`](https://github.com/ditto-assistant/ditto-subnet/commit/585d40f0da8ae29f8f9efbe87e026b4ad529f0a5))


## v0.311.15 (2026-09-25)

### Bug Fixes

- **screener**: Audit v13 preflight review holds
  ([#2291](https://github.com/ditto-assistant/ditto-subnet/pull/2291),
  [`7322852`](https://github.com/ditto-assistant/ditto-subnet/commit/7322852b5ed7bfa1b132cc6700b8b0915fd755ee))


## v0.311.14 (2026-09-25)

### Bug Fixes

- **screener**: Clear proven unreachable preflight leads
  ([#2288](https://github.com/ditto-assistant/ditto-subnet/pull/2288),
  [`1a97adf`](https://github.com/ditto-assistant/ditto-subnet/commit/1a97adfe50b00a9daca169772e698765fc2b9aa4))


## v0.311.13 (2026-09-25)

### Bug Fixes

- **infra**: Pin Docker apt signing key everywhere it is fetched
  ([#2216](https://github.com/ditto-assistant/ditto-subnet/pull/2216),
  [`c61a474`](https://github.com/ditto-assistant/ditto-subnet/commit/c61a47426166e03fa0089fbde30e8eea2f3a0eee))


## v0.311.12 (2026-09-25)

### Bug Fixes

- **screener**: Identify trusted v13 inference URL provenance
  ([#2285](https://github.com/ditto-assistant/ditto-subnet/pull/2285),
  [`48b0986`](https://github.com/ditto-assistant/ditto-subnet/commit/48b0986d96d3ca07c7a963d2d1133cb09dce0ee8))


## v0.311.11 (2026-09-25)

### Bug Fixes

- **screener**: Distinguish suppressed calls from executed ledger
  ([#2284](https://github.com/ditto-assistant/ditto-subnet/pull/2284),
  [`3ca26bd`](https://github.com/ditto-assistant/ditto-subnet/commit/3ca26bd97dd8cba170ab3503a9ef905ca87ee7b7))

- **screener**: Retain image evidence for v13 source holds
  ([#2209](https://github.com/ditto-assistant/ditto-subnet/pull/2209),
  [`04343d3`](https://github.com/ditto-assistant/ditto-subnet/commit/04343d380ca7e3cfb5c0ba82f6e42fc7de68a5a7))


## v0.311.10 (2026-09-25)

### Bug Fixes

- **starter-kit**: Keep abstention model authored
  ([#2281](https://github.com/ditto-assistant/ditto-subnet/pull/2281),
  [`c97f28c`](https://github.com/ditto-assistant/ditto-subnet/commit/c97f28c8f0a373b90cd48c1fe81479c4d433b752))


## v0.311.9 (2026-09-25)

### Bug Fixes

- **screener**: Preserve report-only canary completion
  ([#2283](https://github.com/ditto-assistant/ditto-subnet/pull/2283),
  [`e33555f`](https://github.com/ditto-assistant/ditto-subnet/commit/e33555f543da0276cdbdd72e3b1133369bcfa1cb))


## v0.311.8 (2026-09-25)

### Bug Fixes

- **platform**: Honor V13 scorer pin for maintenance leases
  ([#2280](https://github.com/ditto-assistant/ditto-subnet/pull/2280),
  [`094704b`](https://github.com/ditto-assistant/ditto-subnet/commit/094704b1bb3b4a208cac2657320ecac8693dc8a7))


## v0.311.7 (2026-09-25)

### Bug Fixes

- **screener**: Raise bounded L2 effective-input budget
  ([#2278](https://github.com/ditto-assistant/ditto-subnet/pull/2278),
  [`85248e2`](https://github.com/ditto-assistant/ditto-subnet/commit/85248e2d8d20dae1cf22ed95ac23b989b4aa1669))


## v0.311.6 (2026-09-25)

### Bug Fixes

- **platform**: Rotate V13 scorer packets with guarded history
  ([#2273](https://github.com/ditto-assistant/ditto-subnet/pull/2273),
  [`ab20425`](https://github.com/ditto-assistant/ditto-subnet/commit/ab20425d58094c23a13bbd5874249dceb4d48c8e))


## v0.311.5 (2026-09-25)

### Bug Fixes

- **screener**: Align V13 audit and claim wire contracts
  ([#2272](https://github.com/ditto-assistant/ditto-subnet/pull/2272),
  [`3fee30d`](https://github.com/ditto-assistant/ditto-subnet/commit/3fee30d1e29085500a4adeb502d65415edbb64b7))


## v0.311.4 (2026-09-25)

### Bug Fixes

- **screener**: Allow higher operator L2 review budgets
  ([#2271](https://github.com/ditto-assistant/ditto-subnet/pull/2271),
  [`30daafc`](https://github.com/ditto-assistant/ditto-subnet/commit/30daafc92ea4c8ea93009110853a664c5bfe771f))


## v0.311.3 (2026-09-25)

### Bug Fixes

- **screener**: Keep canary scorer lease valid through L1 review
  ([#2270](https://github.com/ditto-assistant/ditto-subnet/pull/2270),
  [`daec802`](https://github.com/ditto-assistant/ditto-subnet/commit/daec802d9802d3005f9244fc15ed43d4ede3cc3c))


## v0.311.2 (2026-09-25)

### Bug Fixes

- **platform**: Accept JSON UUIDs for L2 canary scheduling
  ([#2269](https://github.com/ditto-assistant/ditto-subnet/pull/2269),
  [`36e1a7b`](https://github.com/ditto-assistant/ditto-subnet/commit/36e1a7b0a999f603d5ba73bf1398d6cda2cf1da7))


## v0.311.1 (2026-09-24)

### Bug Fixes

- **backroom**: Expose guarded validator issuance pause in MCP
  ([#2268](https://github.com/ditto-assistant/ditto-subnet/pull/2268),
  [`5b121de`](https://github.com/ditto-assistant/ditto-subnet/commit/5b121de573aa932790f4f8fd4beb0825d99836ef))


## v0.311.0 (2026-09-24)

### Features

- **platform**: Pin v13 scorer cohort for signed L2 leases
  ([#2266](https://github.com/ditto-assistant/ditto-subnet/pull/2266),
  [`f173785`](https://github.com/ditto-assistant/ditto-subnet/commit/f1737858e574089c1e561c1e870997688d99e6a9))

- **screener**: Add isolated L2 report canary queue
  ([#2265](https://github.com/ditto-assistant/ditto-subnet/pull/2265),
  [`28b0736`](https://github.com/ditto-assistant/ditto-subnet/commit/28b07367d8bf98333b1a48494c857367aee8cda1))


## v0.310.1 (2026-09-24)

### Bug Fixes

- **screener**: Bind L2 to signed scorer cohort evidence
  ([#2259](https://github.com/ditto-assistant/ditto-subnet/pull/2259),
  [`e505595`](https://github.com/ditto-assistant/ditto-subnet/commit/e5055957c8c65e824f64d90cee66074d3db73afd))


## v0.310.0 (2026-09-24)

### Bug Fixes

- **platform**: Pin first released replay runner
  ([#2262](https://github.com/ditto-assistant/ditto-subnet/pull/2262),
  [`bfacdf4`](https://github.com/ditto-assistant/ditto-subnet/commit/bfacdf4e657979858a9f657bf4fb19588e1b007e))

### Features

- Wire independent screener replay host unit
  ([#2261](https://github.com/ditto-assistant/ditto-subnet/pull/2261),
  [`218f32c`](https://github.com/ditto-assistant/ditto-subnet/commit/218f32c163ed4af3a697ea265fb76d60c3877988))


## v0.309.0 (2026-09-24)

### Features

- **backroom**: Expose guarded V13 replay process controls
  ([#2196](https://github.com/ditto-assistant/ditto-subnet/pull/2196),
  [`77e01f8`](https://github.com/ditto-assistant/ditto-subnet/commit/77e01f8087cfe5901b696d8d871d01e5cc64e046))

- **platform**: Bind V13 replay leases to registered process keys
  ([#2194](https://github.com/ditto-assistant/ditto-subnet/pull/2194),
  [`3d42b61`](https://github.com/ditto-assistant/ditto-subnet/commit/3d42b615f1331fd872e384ff527a5b507e41581c))

- **platform**: Verify v13 replay process proofs
  ([#2192](https://github.com/ditto-assistant/ditto-subnet/pull/2192),
  [`72173ba`](https://github.com/ditto-assistant/ditto-subnet/commit/72173ba2425a3166f0d6cb737beaffb552c92d58))

- **screening**: Define v13 replay process proof contract
  ([#2190](https://github.com/ditto-assistant/ditto-subnet/pull/2190),
  [`30ea10b`](https://github.com/ditto-assistant/ditto-subnet/commit/30ea10bbd6c66a8e29d74c0611b086929ba27866))


## v0.308.1 (2026-09-24)

### Bug Fixes

- **platform**: Tolerate capped stale migration statuses
  ([#2255](https://github.com/ditto-assistant/ditto-subnet/pull/2255),
  [`4594918`](https://github.com/ditto-assistant/ditto-subnet/commit/4594918dc3a837f4aff08673d0e4cfa473fd1f4f))


## v0.308.0 (2026-09-24)

### Bug Fixes

- **platform**: Avoid duplicate migration sweep statuses
  ([#2215](https://github.com/ditto-assistant/ditto-subnet/pull/2215),
  [`211ff33`](https://github.com/ditto-assistant/ditto-subnet/commit/211ff33b97081e8e8d8a9726f82864612a9976f7))

- **screener**: Admit failed source reviews to v13 replay
  ([#2254](https://github.com/ditto-assistant/ditto-subnet/pull/2254),
  [`730d7eb`](https://github.com/ditto-assistant/ditto-subnet/commit/730d7eb53ce5378b2749152f53a7536d62c1ceb2))

### Features

- **backroom**: Expose v13 private provenance controls
  ([#2249](https://github.com/ditto-assistant/ditto-subnet/pull/2249),
  [`f396629`](https://github.com/ditto-assistant/ditto-subnet/commit/f3966299ace40f86893c42c5433b2c3ab4b6da27))

- **platform**: Bind v13 private generation to replay images
  ([#2238](https://github.com/ditto-assistant/ditto-subnet/pull/2238),
  [`ec8940e`](https://github.com/ditto-assistant/ditto-subnet/commit/ec8940efa8923dee993c20f890e63dcc336ba1b1))

- **platform**: Report conservative v13 private statistics
  ([#2244](https://github.com/ditto-assistant/ditto-subnet/pull/2244),
  [`963c8fb`](https://github.com/ditto-assistant/ditto-subnet/commit/963c8fbd16f121c7244265cce9b95546ef3ec780))

- **screener**: Cap matched v13 private replay spending
  ([#2245](https://github.com/ditto-assistant/ditto-subnet/pull/2245),
  [`a589090`](https://github.com/ditto-assistant/ditto-subnet/commit/a589090f006d5784cb63a6cad8247e93e2647666))

- **screener**: Execute replay-bound v13 private cases with signed reports
  ([#2243](https://github.com/ditto-assistant/ditto-subnet/pull/2243),
  [`539b475`](https://github.com/ditto-assistant/ditto-subnet/commit/539b4753e025ab49061aa822c295ecac1d16db5a))

- **screener**: Record signed v13 replay observations
  ([#2235](https://github.com/ditto-assistant/ditto-subnet/pull/2235),
  [`56604a7`](https://github.com/ditto-assistant/ditto-subnet/commit/56604a7132362da99214caf7fbd0f12a92b1870c))

- **screener**: Verify replay image tar identity
  ([#2236](https://github.com/ditto-assistant/ditto-subnet/pull/2236),
  [`f2f1bd5`](https://github.com/ditto-assistant/ditto-subnet/commit/f2f1bd56528b4ebd4cae7a6085175aa64a7ef533))


## v0.307.7 (2026-09-24)

### Bug Fixes

- **screener**: Honor configured L3 review step budget
  ([#2252](https://github.com/ditto-assistant/ditto-subnet/pull/2252),
  [`4a2718d`](https://github.com/ditto-assistant/ditto-subnet/commit/4a2718d8be64cf0cf574bc17344ddadfc2770eb3))


## v0.307.6 (2026-09-24)

### Bug Fixes

- **dashboard**: Label incomplete screening accurately
  ([#2251](https://github.com/ditto-assistant/ditto-subnet/pull/2251),
  [`44c2070`](https://github.com/ditto-assistant/ditto-subnet/commit/44c207027afbb221b907c77840f2bc2bf8ed451c))


## v0.307.5 (2026-09-24)

### Bug Fixes

- **dittobench-api**: Key practice limiter on trusted client IP
  ([#2239](https://github.com/ditto-assistant/ditto-subnet/pull/2239),
  [`515ca20`](https://github.com/ditto-assistant/ditto-subnet/commit/515ca20a646c9550a9e4ba1f15c6b946afabfcd7))


## v0.307.4 (2026-09-24)

### Bug Fixes

- **platform**: Acknowledge disputes after exact rescreen pass
  ([#2248](https://github.com/ditto-assistant/ditto-subnet/pull/2248),
  [`6f3f19a`](https://github.com/ditto-assistant/ditto-subnet/commit/6f3f19a3204d3884111a9e036a09969472e5e292))

- **platform**: Remove the no-op AuthPassThroughMiddleware from the Platform and relay stacks
  ([#2241](https://github.com/ditto-assistant/ditto-subnet/pull/2241),
  [`5d9ae35`](https://github.com/ditto-assistant/ditto-subnet/commit/5d9ae3580bde1d4aea8639525f7b843ce6b6ccfa))

- **screener**: Pin the Packer googlecompute plugin to an exact reviewed version
  ([#2240](https://github.com/ditto-assistant/ditto-subnet/pull/2240),
  [`32d37a4`](https://github.com/ditto-assistant/ditto-subnet/commit/32d37a46849c23dafa033280daa3144d015e7c57))

- **screener**: Retain bounded L2 failure diagnostics
  ([#2250](https://github.com/ditto-assistant/ditto-subnet/pull/2250),
  [`249e512`](https://github.com/ditto-assistant/ditto-subnet/commit/249e512ca04f6f6a4d0ee94b4603cc7ef87a95a1))


## v0.307.3 (2026-09-24)

### Bug Fixes

- **screener**: Accept configured source review step budgets
  ([#2247](https://github.com/ditto-assistant/ditto-subnet/pull/2247),
  [`a2e9eb7`](https://github.com/ditto-assistant/ditto-subnet/commit/a2e9eb761c0f022ee7626a4d70d779c16f718400))


## v0.307.2 (2026-09-24)

### Bug Fixes

- **platform**: Admit audited Subtensor v467 source receipts
  ([#2037](https://github.com/ditto-assistant/ditto-subnet/pull/2037),
  [`4f3b8de`](https://github.com/ditto-assistant/ditto-subnet/commit/4f3b8de5bab9146a7d01e5da13a0b88646d8e0ba))


## v0.307.1 (2026-09-24)

### Bug Fixes

- **screener**: Bound L4 review with v13 evidence fence
  ([#2166](https://github.com/ditto-assistant/ditto-subnet/pull/2166),
  [`1b589b3`](https://github.com/ditto-assistant/ditto-subnet/commit/1b589b351a9428c409765b0cbf963127c6ad7e8f))

- **screener**: Require scored I6 endpoint proof in L4
  ([#2233](https://github.com/ditto-assistant/ditto-subnet/pull/2233),
  [`98c0d82`](https://github.com/ditto-assistant/ditto-subnet/commit/98c0d8265de1edcdc3ae6a31c97bae0606582169))

### Chores

- **tests**: Pin screener negative control boundaries
  ([#2232](https://github.com/ditto-assistant/ditto-subnet/pull/2232),
  [`4e2ccb1`](https://github.com/ditto-assistant/ditto-subnet/commit/4e2ccb191c9106eab6bb8ba392aeaec3c75cfd66))


## v0.307.0 (2026-09-24)

### Features

- **platform**: Publish benchmark rollout promotion progress
  ([#2108](https://github.com/ditto-assistant/ditto-subnet/pull/2108),
  [`e664368`](https://github.com/ditto-assistant/ditto-subnet/commit/e664368970c847750ada739a8e4791a91dd098c0))

- **platform**: Record immutable screening review events
  ([#2217](https://github.com/ditto-assistant/ditto-subnet/pull/2217),
  [`a61a5fa`](https://github.com/ditto-assistant/ditto-subnet/commit/a61a5fa393fc9e06bad9692abbde72b777e9d721))


## v0.306.3 (2026-09-24)

### Bug Fixes

- **validator**: Resolve burn target from registered owner
  ([#2205](https://github.com/ditto-assistant/ditto-subnet/pull/2205),
  [`bbbefb9`](https://github.com/ditto-assistant/ditto-subnet/commit/bbbefb9bf149324ad65f28316bb233a9d514a363))


## v0.306.2 (2026-09-24)

### Bug Fixes

- **screener**: Retry transient image multipart calls
  ([#2025](https://github.com/ditto-assistant/ditto-subnet/pull/2025),
  [`6438aff`](https://github.com/ditto-assistant/ditto-subnet/commit/6438affae38e55d16f733b3924d6a8f982c65dac))


## v0.306.1 (2026-09-24)

### Bug Fixes

- **screener**: Prioritize court concern evidence
  ([#2162](https://github.com/ditto-assistant/ditto-subnet/pull/2162),
  [`0e140f5`](https://github.com/ditto-assistant/ditto-subnet/commit/0e140f5e3145f26aedb4714238a7b432bf196b7e))


## v0.306.0 (2026-09-24)

### Bug Fixes

- **ci**: Serialize migration-order sweep triggers
  ([#2076](https://github.com/ditto-assistant/ditto-subnet/pull/2076),
  [`55c1c04`](https://github.com/ditto-assistant/ditto-subnet/commit/55c1c042d06abf9d9cc16568b207ae2fbbc76801))

- **infra**: Bound Platform PostgreSQL log retention
  ([#2121](https://github.com/ditto-assistant/ditto-subnet/pull/2121),
  [`3a5151d`](https://github.com/ditto-assistant/ditto-subnet/commit/3a5151d02a64b7387d7e957c811e193f70f4500c))

- **platform**: Show the current reason for a reopened review hold
  ([#2125](https://github.com/ditto-assistant/ditto-subnet/pull/2125),
  [`8d42e15`](https://github.com/ditto-assistant/ditto-subnet/commit/8d42e15fa3581481e965345fab6089a003d2600c))

- **screener**: Harden legacy worker unit and lock CI uv installs
  ([#2062](https://github.com/ditto-assistant/ditto-subnet/pull/2062),
  [`a1c3b4c`](https://github.com/ditto-assistant/ditto-subnet/commit/a1c3b4c8a7405eef154c479b8689a84c50bb6667))

### Documentation

- **platform**: Document last_provider_success_at as last GCE fleet read
  ([#2082](https://github.com/ditto-assistant/ditto-subnet/pull/2082),
  [`fdad2fb`](https://github.com/ditto-assistant/ditto-subnet/commit/fdad2fb473cf31b37acd36645407b5dc0ce521b8))

### Features

- **platform**: Add ordinary source-review queue-age SLO
  ([#2134](https://github.com/ditto-assistant/ditto-subnet/pull/2134),
  [`a38e643`](https://github.com/ditto-assistant/ditto-subnet/commit/a38e643c252126c15461ee167e7be6313c5ecc07))

- **platform,backroom**: Expose chat failure taxonomy
  ([#2109](https://github.com/ditto-assistant/ditto-subnet/pull/2109),
  [`35f9b70`](https://github.com/ditto-assistant/ditto-subnet/commit/35f9b704fa6ea3a323bf1ade4bb5f19f8aa2f066))


## v0.305.0 (2026-09-24)

### Bug Fixes

- **screener**: Retry idempotent image upload initiation
  ([#2199](https://github.com/ditto-assistant/ditto-subnet/pull/2199),
  [`0ef06f3`](https://github.com/ditto-assistant/ditto-subnet/commit/0ef06f3245d66dae29c6d907eef9a99ac6302260))

### Documentation

- **governance**: Define signed bounty claims
  ([#2070](https://github.com/ditto-assistant/ditto-subnet/pull/2070),
  [`97ca7e2`](https://github.com/ditto-assistant/ditto-subnet/commit/97ca7e255a58993cd63431b6024eec9b5c2d016f))

### Features

- **platform,backroom**: Show infrastructure retry backoff and breaker state
  ([#2084](https://github.com/ditto-assistant/ditto-subnet/pull/2084),
  [`0512988`](https://github.com/ditto-assistant/ditto-subnet/commit/0512988f21d8c3033f038f8493f9e28513c155a1))


## v0.304.1 (2026-09-24)

### Bug Fixes

- **platform**: Make screened image upload initiation idempotent
  ([#2198](https://github.com/ditto-assistant/ditto-subnet/pull/2198),
  [`c65f8a6`](https://github.com/ditto-assistant/ditto-subnet/commit/c65f8a6849e3db4da6d2d47a049575cfe54cf4b5))


## v0.304.0 (2026-09-24)

### Bug Fixes

- **backroom**: Cap OAuth grants to requested and consented scopes
  ([#2089](https://github.com/ditto-assistant/ditto-subnet/pull/2089),
  [`75ac116`](https://github.com/ditto-assistant/ditto-subnet/commit/75ac116f61d704d5af3a3fdf3e8bd7e692db0022))

- **dittobench-api**: Accept the empty attestation config BuildKit writes
  ([#2065](https://github.com/ditto-assistant/ditto-subnet/pull/2065),
  [`c41000b`](https://github.com/ditto-assistant/ditto-subnet/commit/c41000bbac01dec6cd22ceb0baf11ecb0fb7bc3d))

- **dittobench-api**: Refuse private harness with screened images
  ([#2061](https://github.com/ditto-assistant/ditto-subnet/pull/2061),
  [`361e347`](https://github.com/ditto-assistant/ditto-subnet/commit/361e347b3b1c50552ca3b2a6396a97ec4e00a732))

### Chores

- **tests**: Stop the L2 review suite hanging on a root worker
  ([#2067](https://github.com/ditto-assistant/ditto-subnet/pull/2067),
  [`7bda2a5`](https://github.com/ditto-assistant/ditto-subnet/commit/7bda2a5ea522878cdf56a8b00d982f943b590184))

### Features

- **platform**: Expose owner retest admission decisions
  ([#2110](https://github.com/ditto-assistant/ditto-subnet/pull/2110),
  [`0916d22`](https://github.com/ditto-assistant/ditto-subnet/commit/0916d22509450b693d576dca356ae49b1638fdd6))

- **platform**: Name scoring and emission bench versions apart
  ([#2098](https://github.com/ditto-assistant/ditto-subnet/pull/2098),
  [`2917ee0`](https://github.com/ditto-assistant/ditto-subnet/commit/2917ee0a14492bfc139fa77ee9f82c37aa663bf3))


## v0.303.1 (2026-09-23)

### Bug Fixes

- **platform**: Recheck v13 replay readiness before each claim
  ([#2186](https://github.com/ditto-assistant/ditto-subnet/pull/2186),
  [`5315b95`](https://github.com/ditto-assistant/ditto-subnet/commit/5315b95373ff74cdbac3733b5fd4ba2b287e6a40))

### Chores

- **tests**: Split Platform endpoint verification shard
  ([#2195](https://github.com/ditto-assistant/ditto-subnet/pull/2195),
  [`1199a8c`](https://github.com/ditto-assistant/ditto-subnet/commit/1199a8c642c5a32c2b8c0f0dde920ca500ffe7a9))


## v0.303.0 (2026-09-23)

### Features

- **platform**: Register V13 packages by generation group
  ([#2180](https://github.com/ditto-assistant/ditto-subnet/pull/2180),
  [`8bb30c3`](https://github.com/ditto-assistant/ditto-subnet/commit/8bb30c37d78f45fe8fe1ba2eedaffd5ab8ca98ba))


## v0.302.0 (2026-09-23)

### Features

- **backroom**: Expose verified images for exact V13 attempts
  ([#2189](https://github.com/ditto-assistant/ditto-subnet/pull/2189),
  [`1ea8233`](https://github.com/ditto-assistant/ditto-subnet/commit/1ea8233c7be2c3e1d2b845ddbc633a1fd2fffd07))


## v0.301.0 (2026-09-23)

### Features

- **platform**: Guard V13 replay capacity activation
  ([`d79e477`](https://github.com/ditto-assistant/ditto-subnet/commit/d79e4777e8e37ba63d9f72b45bd8dff36b674bfd))

- **platform**: Record V13 private generation starts
  ([`7456bed`](https://github.com/ditto-assistant/ditto-subnet/commit/7456bedb844fd5bb5c932fdab4589edf5ffedf09))

- **screening**: Bind V13 matched control to sealed private cases
  ([`acaa64f`](https://github.com/ditto-assistant/ditto-subnet/commit/acaa64f58c346d89c1e585153a0981bcb6c383cd))


## v0.300.0 (2026-09-23)

### Features

- **platform**: Record future V13 hold deadlines under guarded start
  ([`7b9287c`](https://github.com/ditto-assistant/ditto-subnet/commit/7b9287ccf4a7e6619b949a5ec89f99e6cfd3b23c))


## v0.299.0 (2026-09-23)

### Features

- **backroom**: Add sealed report-only replay executor adapter
  ([`302c9db`](https://github.com/ditto-assistant/ditto-subnet/commit/302c9dbcf39b2d22a5a838c1c3447429d58670da))


## v0.298.0 (2026-09-23)

### Bug Fixes

- **screener**: Retain L4 telemetry on completed refusals
  ([`2a219ca`](https://github.com/ditto-assistant/ditto-subnet/commit/2a219ca8ffdaa98c23e1198f6bd2b506f96574c5))

### Features

- **infra**: Prepare independent second screener identity
  ([#2172](https://github.com/ditto-assistant/ditto-subnet/pull/2172),
  [`de21642`](https://github.com/ditto-assistant/ditto-subnet/commit/de2164205f2efd94064d40c00f55f49a095cbb44))

- **platform**: Add report-only held-artifact replay lease
  ([#2170](https://github.com/ditto-assistant/ditto-subnet/pull/2170),
  [`37a3550`](https://github.com/ditto-assistant/ditto-subnet/commit/37a355053b94fea2027be50e26e28289ff5fa12d))

- **platform**: Bound V13 replay lease renewals
  ([`cd29e30`](https://github.com/ditto-assistant/ditto-subnet/commit/cd29e30c785a13aba6189b951eff5850ceaa3652))


## v0.297.0 (2026-09-23)

### Features

- **platform**: Expose exact V13 review deadline diagnostic
  ([#2171](https://github.com/ditto-assistant/ditto-subnet/pull/2171),
  [`4156340`](https://github.com/ditto-assistant/ditto-subnet/commit/41563403656879c5d5d746af713af1c9c78c213f))


## v0.296.0 (2026-09-23)

### Features

- **platform**: Register V13 private package prerequisites
  ([#2168](https://github.com/ditto-assistant/ditto-subnet/pull/2168),
  [`a4c9c96`](https://github.com/ditto-assistant/ditto-subnet/commit/a4c9c96d666759bc81a99b607e699a260c3523cb))

- **scorer**: Expose settled V13 verifier case ledger
  ([#2169](https://github.com/ditto-assistant/ditto-subnet/pull/2169),
  [`28e37e1`](https://github.com/ditto-assistant/ditto-subnet/commit/28e37e1c33407f9504feac67015b999b6c98c8f1))

- **screener**: Persist text-free L4 completion receipts
  ([#2165](https://github.com/ditto-assistant/ditto-subnet/pull/2165),
  [`e936112`](https://github.com/ditto-assistant/ditto-subnet/commit/e936112f0965074ad6a30616a5b612b731ed152d))


## v0.295.1 (2026-09-23)

### Bug Fixes

- **screener**: Require scored endpoint proof for I6 holds
  ([#2167](https://github.com/ditto-assistant/ditto-subnet/pull/2167),
  [`653ae51`](https://github.com/ditto-assistant/ditto-subnet/commit/653ae51a66e5e1f7a4f050f68bc8e4bc0d081045))


## v0.295.0 (2026-09-23)

### Bug Fixes

- **screener**: Bound court streams without tool progress
  ([#2154](https://github.com/ditto-assistant/ditto-subnet/pull/2154),
  [`4911f0e`](https://github.com/ditto-assistant/ditto-subnet/commit/4911f0e4f92e0393671a841471cb64585d23af7d))

### Features

- **backroom**: Expose bounded L4 attempt telemetry cohort
  ([#2157](https://github.com/ditto-assistant/ditto-subnet/pull/2157),
  [`e311765`](https://github.com/ditto-assistant/ditto-subnet/commit/e311765d9957061497171db48e456082a17996b6))

- **protocol**: Provision and execute sealed V13 private pairs
  ([#2155](https://github.com/ditto-assistant/ditto-subnet/pull/2155),
  [`0b11a2d`](https://github.com/ditto-assistant/ditto-subnet/commit/0b11a2d291fe32b3d9c018414156a2c90d3cb907))


## v0.294.0 (2026-09-23)

### Features

- **protocol**: Define sealed V13 private package contract
  ([#2153](https://github.com/ditto-assistant/ditto-subnet/pull/2153),
  [`256d252`](https://github.com/ditto-assistant/ditto-subnet/commit/256d2523ad7ff7542812bdcf09b92aa70e139f97))


## v0.293.0 (2026-09-23)

### Features

- **platform**: Store bound source-review deadline windows
  ([#2148](https://github.com/ditto-assistant/ditto-subnet/pull/2148),
  [`b60abbb`](https://github.com/ditto-assistant/ditto-subnet/commit/b60abbbf017c436db10d345c25ca1e5dcfb3ebc9))


## v0.292.1 (2026-09-23)

### Bug Fixes

- **platform**: Verify V13 mechanical receipt identity
  ([#2151](https://github.com/ditto-assistant/ditto-subnet/pull/2151),
  [`22dfa21`](https://github.com/ditto-assistant/ditto-subnet/commit/22dfa210e1ed753f499ee6ef369ad661da263cfe))


## v0.292.0 (2026-09-23)

### Features

- **platform**: Pin screening attempt artifact SHA
  ([#2149](https://github.com/ditto-assistant/ditto-subnet/pull/2149),
  [`18a2e21`](https://github.com/ditto-assistant/ditto-subnet/commit/18a2e21ad9fb531c5d508ef9b861f73f6712351c))


## v0.291.0 (2026-09-23)

### Features

- **screener**: Observe bounded V13 runtime semantics
  ([#2147](https://github.com/ditto-assistant/ditto-subnet/pull/2147),
  [`97d741b`](https://github.com/ditto-assistant/ditto-subnet/commit/97d741b731c0e04be8e58dfc1de11da760ba9e2e))


## v0.290.1 (2026-09-23)

### Bug Fixes

- **screener**: Use tool-quality routing for adjudication
  ([#2150](https://github.com/ditto-assistant/ditto-subnet/pull/2150),
  [`938ea0a`](https://github.com/ditto-assistant/ditto-subnet/commit/938ea0aa6f94ee5a052412e157d851529e8b8ee2))

### Documentation

- **skills**: Add browser-based Discord miner triage
  ([#2143](https://github.com/ditto-assistant/ditto-subnet/pull/2143),
  [`9fae617`](https://github.com/ditto-assistant/ditto-subnet/commit/9fae61743f005987d4a28e082c362d46d36b36f9))


## v0.290.0 (2026-09-23)

### Bug Fixes

- **platform**: Honor node scope in screener settings status
  ([#2146](https://github.com/ditto-assistant/ditto-subnet/pull/2146),
  [`d84108a`](https://github.com/ditto-assistant/ditto-subnet/commit/d84108a1fc376151667d778eb2cd3a3d5b9ab5c6))

- **screener**: Classify L4 completion ceiling without verdict
  ([#2144](https://github.com/ditto-assistant/ditto-subnet/pull/2144),
  [`246e889`](https://github.com/ditto-assistant/ditto-subnet/commit/246e889f89f43fbedceb7f318df771df7c2814f8))

### Features

- **screener**: Record bounded v13 runtime observations
  ([#2145](https://github.com/ditto-assistant/ditto-subnet/pull/2145),
  [`03b38f5`](https://github.com/ditto-assistant/ditto-subnet/commit/03b38f543db4e6bedecd7fb56f13fad56c79ad94))


## v0.289.0 (2026-09-23)

### Features

- **screener**: Record exact v13 mechanical verification receipts
  ([#2142](https://github.com/ditto-assistant/ditto-subnet/pull/2142),
  [`ccf9b91`](https://github.com/ditto-assistant/ditto-subnet/commit/ccf9b9195299de8fd85b9c5d9d0e312cc546a40d))


## v0.288.0 (2026-09-23)

### Bug Fixes

- **screener**: Add independent L4 completion cap
  ([#2141](https://github.com/ditto-assistant/ditto-subnet/pull/2141),
  [`0788aa8`](https://github.com/ditto-assistant/ditto-subnet/commit/0788aa8c38ffe5d2d0732040ea414ed7dbbe41ba))

### Features

- **platform**: Expose exact v13 verification receipt readiness
  ([#2139](https://github.com/ditto-assistant/ditto-subnet/pull/2139),
  [`15bd380`](https://github.com/ditto-assistant/ditto-subnet/commit/15bd3807e36649bd5f3cb0b59a4488b9f20ee58e))


## v0.287.11 (2026-09-23)

### Bug Fixes

- **screener**: Preload optional gate configuration for source court
  ([#2140](https://github.com/ditto-assistant/ditto-subnet/pull/2140),
  [`3a7980e`](https://github.com/ditto-assistant/ditto-subnet/commit/3a7980e4f52113841025da876c587edc8eba51ee))


## v0.287.10 (2026-09-23)

### Bug Fixes

- **screener**: Expose safe per-request adjudicator timeline
  ([#2138](https://github.com/ditto-assistant/ditto-subnet/pull/2138),
  [`beac737`](https://github.com/ditto-assistant/ditto-subnet/commit/beac7375f92be876a9bcbd23de0c6ba35e16541c))


## v0.287.9 (2026-09-23)

### Bug Fixes

- **screener**: Accept repeated streamed tool names
  ([#2137](https://github.com/ditto-assistant/ditto-subnet/pull/2137),
  [`4c88200`](https://github.com/ditto-assistant/ditto-subnet/commit/4c882003763f729cc00b6f912f71a62dc792f8a4))


## v0.287.8 (2026-09-23)

### Bug Fixes

- **screener**: Allow v13 court to hold incomplete evidence
  ([#2136](https://github.com/ditto-assistant/ditto-subnet/pull/2136),
  [`9ed75ac`](https://github.com/ditto-assistant/ditto-subnet/commit/9ed75ac8af38184897bef65d3a45d566e6c5d7ff))


## v0.287.7 (2026-09-23)

### Bug Fixes

- **screener**: Distinguish adjudicator wire and tool bounds
  ([#2135](https://github.com/ditto-assistant/ditto-subnet/pull/2135),
  [`a098474`](https://github.com/ditto-assistant/ditto-subnet/commit/a09847496c18840233748a43053b5205d250e235))


## v0.287.6 (2026-09-23)

### Bug Fixes

- **screener**: Refuse same-turn adjudicator verdicts
  ([#2132](https://github.com/ditto-assistant/ditto-subnet/pull/2132),
  [`0545d4f`](https://github.com/ditto-assistant/ditto-subnet/commit/0545d4f433bfc459995f713a8d6a149c6d6126ac))


## v0.287.5 (2026-09-23)

### Bug Fixes

- **screener**: Prioritize throughput for adjudicator routing
  ([#2131](https://github.com/ditto-assistant/ditto-subnet/pull/2131),
  [`c1c0164`](https://github.com/ditto-assistant/ditto-subnet/commit/c1c01647a570065fd80dc6259de1fdf14b2f7f78))


## v0.287.4 (2026-09-23)

### Bug Fixes

- **screener**: Block clearance with unseen source leads
  ([#2130](https://github.com/ditto-assistant/ditto-subnet/pull/2130),
  [`21459c9`](https://github.com/ditto-assistant/ditto-subnet/commit/21459c910c2b3b67806531d62886a003dba0db26))


## v0.287.3 (2026-09-23)

### Bug Fixes

- **screener**: Bound adjudicator tool data separately from wire
  ([#2128](https://github.com/ditto-assistant/ditto-subnet/pull/2128),
  [`c8c7934`](https://github.com/ditto-assistant/ditto-subnet/commit/c8c79345e60a9645866e28c848b11ed9c4b9b782))


## v0.287.2 (2026-09-23)

### Bug Fixes

- **screener**: Retry court provider errors and classify failed responses
  ([#2127](https://github.com/ditto-assistant/ditto-subnet/pull/2127),
  [`d4345c6`](https://github.com/ditto-assistant/ditto-subnet/commit/d4345c66d6c6974770c2ecbfab0d352350660bbd))


## v0.287.1 (2026-09-23)

### Bug Fixes

- **infra**: Preserve live screener identity and datagen revision
  ([#2124](https://github.com/ditto-assistant/ditto-subnet/pull/2124),
  [`34f985f`](https://github.com/ditto-assistant/ditto-subnet/commit/34f985f99cfafa79b6b015967bf92e5ad13ee0a5))

- **screener**: Mirror scorer tool capability endpoint in audits
  ([#2126](https://github.com/ditto-assistant/ditto-subnet/pull/2126),
  [`cccd820`](https://github.com/ditto-assistant/ditto-subnet/commit/cccd8209c41412e2adb45eda2c9a7ed82754f143))

### Chores

- **infra**: Prepare stopped GCP screener retirement
  ([#2112](https://github.com/ditto-assistant/ditto-subnet/pull/2112),
  [`0da0265`](https://github.com/ditto-assistant/ditto-subnet/commit/0da02650330f4458d9f8fb3f32482d552fb20f76))

- **infra**: Remove stopped GCP screener pet
  ([#2113](https://github.com/ditto-assistant/ditto-subnet/pull/2113),
  [`6c1ec92`](https://github.com/ditto-assistant/ditto-subnet/commit/6c1ec92e269c9b7b613736a289eb112aecf31998))


## v0.287.0 (2026-09-23)

### Features

- **infra**: Add cache cleanup to Hetzner screeners
  ([#2111](https://github.com/ditto-assistant/ditto-subnet/pull/2111),
  [`9ab5fbe`](https://github.com/ditto-assistant/ditto-subnet/commit/9ab5fbe1604710007eba97530eb80d425c930d7e))


## v0.286.3 (2026-09-23)

### Bug Fixes

- **dashboard**: Stop labeling deferred source review as an integrity finding
  ([#2077](https://github.com/ditto-assistant/ditto-subnet/pull/2077),
  [`33101d7`](https://github.com/ditto-assistant/ditto-subnet/commit/33101d7122453e1c6e46bfbad01de55832c26b64))

- **screener**: Avoid false remote-endpoint source holds
  ([`1180588`](https://github.com/ditto-assistant/ditto-subnet/commit/1180588961fb96708d5cc7de3a883f61cde45fad))

- **screener**: Bound Rust test masking across preflight
  ([#2093](https://github.com/ditto-assistant/ditto-subnet/pull/2093),
  [`6d71ab8`](https://github.com/ditto-assistant/ditto-subnet/commit/6d71ab8494af805ff007b63024bc751bf3c4146f))

- **screener**: Record which upstream served a failed court run
  ([#2102](https://github.com/ditto-assistant/ditto-subnet/pull/2102),
  [`2ef1c78`](https://github.com/ditto-assistant/ditto-subnet/commit/2ef1c78f226176dca167e8d4f56afcf0d3a91e2f))

- **screener**: Stream adjudicator tool calls with idle bound
  ([`60a359d`](https://github.com/ditto-assistant/ditto-subnet/commit/60a359d918bf5bb7aa01adce3e91f3217a82c98c))


## v0.286.2 (2026-09-23)

### Bug Fixes

- **platform**: Accept developer messages on inference relay
  ([#2116](https://github.com/ditto-assistant/ditto-subnet/pull/2116),
  [`53db862`](https://github.com/ditto-assistant/ditto-subnet/commit/53db8624257a6ce2de2a41f27ec4491c8dcf94c7))


## v0.286.1 (2026-09-23)

### Bug Fixes

- **platform**: Retry Docker build infrastructure failures
  ([#2083](https://github.com/ditto-assistant/ditto-subnet/pull/2083),
  [`076952c`](https://github.com/ditto-assistant/ditto-subnet/commit/076952cc3b6468defc54c9ecb0853d77bf530c76))


## v0.286.0 (2026-09-23)

### Bug Fixes

- **platform**: Admit stronger owner generations to retest catch-up
  ([#2106](https://github.com/ditto-assistant/ditto-subnet/pull/2106),
  [`11170d6`](https://github.com/ditto-assistant/ditto-subnet/commit/11170d61740eb70aab6cfd1dc161bc89753158e2))

### Features

- **infra**: Add bounded BuildKit cache cleanup timer to screener hosts
  ([#2063](https://github.com/ditto-assistant/ditto-subnet/pull/2063),
  [`c65faec`](https://github.com/ditto-assistant/ditto-subnet/commit/c65faec9b66b5b7b1df9c77fdd671bce0c8cd843))


## v0.285.5 (2026-09-22)

### Bug Fixes

- **inference**: Restore aggregate provider fallbacks
  ([#2104](https://github.com/ditto-assistant/ditto-subnet/pull/2104),
  [`0224576`](https://github.com/ditto-assistant/ditto-subnet/commit/022457647167e18566d7b6ba43858078e27bec9e))


## v0.285.4 (2026-09-22)

### Bug Fixes

- **relay**: Isolate embedding backpressure from chat circuit
  ([#2101](https://github.com/ditto-assistant/ditto-subnet/pull/2101),
  [`bfb36bb`](https://github.com/ditto-assistant/ditto-subnet/commit/bfb36bb3b453bc4347e38cd8a551fb0755cb3322))


## v0.285.3 (2026-09-22)

### Bug Fixes

- **screener**: Expose sanitized adjudicator failure diagnostics
  ([#2095](https://github.com/ditto-assistant/ditto-subnet/pull/2095),
  [`39456b5`](https://github.com/ditto-assistant/ditto-subnet/commit/39456b52d5d6aef4fd1f6fcaa7918919d7314322))


## v0.285.2 (2026-09-22)

### Bug Fixes

- **platform**: Distinguish interrupted screening from historical work
  ([#2092](https://github.com/ditto-assistant/ditto-subnet/pull/2092),
  [`392b714`](https://github.com/ditto-assistant/ditto-subnet/commit/392b714101030b64beef14845d02d9027271e7fc))


## v0.285.1 (2026-09-22)

### Bug Fixes

- **screener**: Keep shadow seed notes off failure feedback
  ([#2086](https://github.com/ditto-assistant/ditto-subnet/pull/2086),
  [`0391d9c`](https://github.com/ditto-assistant/ditto-subnet/commit/0391d9c279817f9372dd7d5eff671703e0a1a653))


## v0.285.0 (2026-09-21)

### Features

- **screener**: Probe /seed after the health gate
  ([#2040](https://github.com/ditto-assistant/ditto-subnet/pull/2040),
  [`cf7db75`](https://github.com/ditto-assistant/ditto-subnet/commit/cf7db7589a52f5e27ad41aab5bb7d13f1410dc0a))


## v0.284.2 (2026-09-21)

### Bug Fixes

- **backroom**: Retain bounded validator run progress
  ([#2078](https://github.com/ditto-assistant/ditto-subnet/pull/2078),
  [`676231a`](https://github.com/ditto-assistant/ditto-subnet/commit/676231a45a38cbe969f5ff4ce1058d69c31989ef))


## v0.284.1 (2026-09-21)

### Bug Fixes

- Diagnose stalled rollouts and classify provider error metadata
  ([#2072](https://github.com/ditto-assistant/ditto-subnet/pull/2072),
  [`2331df9`](https://github.com/ditto-assistant/ditto-subnet/commit/2331df96546369de4615d601942f05d430fee547))


## v0.284.0 (2026-09-21)

### Features

- **platform**: Prune screener capacity events after 30 days
  ([#2059](https://github.com/ditto-assistant/ditto-subnet/pull/2059),
  [`34d2f91`](https://github.com/ditto-assistant/ditto-subnet/commit/34d2f910b02f3cd2c9b3539b836c38252895eaeb))


## v0.283.0 (2026-09-20)

### Features

- **bench**: Add deterministic enterprise world foundation
  ([#2029](https://github.com/ditto-assistant/ditto-subnet/pull/2029),
  [`aa10eb9`](https://github.com/ditto-assistant/ditto-subnet/commit/aa10eb9b84e7af2d2160b4db8378b36b0c67882e))

- **bench**: Compose enterprise queries and document formats
  ([#2030](https://github.com/ditto-assistant/ditto-subnet/pull/2030),
  [`13f1e13`](https://github.com/ditto-assistant/ditto-subnet/commit/13f1e13b1336313f1e84ff821e6c6b246d00b5c5))

- **bench**: Launch deterministic V13 enterprise slice
  ([#2033](https://github.com/ditto-assistant/ditto-subnet/pull/2033),
  [`171624b`](https://github.com/ditto-assistant/ditto-subnet/commit/171624b9797bcca61a0b29c6ee878d43313ca35e))

- **bench**: Score deterministic enterprise query groups
  ([#2032](https://github.com/ditto-assistant/ditto-subnet/pull/2032),
  [`caf3179`](https://github.com/ditto-assistant/ditto-subnet/commit/caf31793deddb9131edc769656880262fd6eb05c))


## v0.282.2 (2026-09-19)

### Bug Fixes

- **platform**: Fold continual history into pinned crown
  ([#2023](https://github.com/ditto-assistant/ditto-subnet/pull/2023),
  [`51a3b9c`](https://github.com/ditto-assistant/ditto-subnet/commit/51a3b9c72729c53143744366334a4f6d17bbf965))


## v0.282.1 (2026-09-19)

### Bug Fixes

- **screener**: Honor conversation operation deadlines
  ([#2021](https://github.com/ditto-assistant/ditto-subnet/pull/2021),
  [`8f24878`](https://github.com/ditto-assistant/ditto-subnet/commit/8f248780ca2e70b0ff5123b31ae13f98905f384f))


## v0.282.0 (2026-09-19)

### Bug Fixes

- **scorer**: Stop charging v13 declarative acknowledgements as memory over-calls
  ([#1935](https://github.com/ditto-assistant/ditto-subnet/pull/1935),
  [`4baf33b`](https://github.com/ditto-assistant/ditto-subnet/commit/4baf33b887f209d9f8e6b3b01e0c5bf5af06f343))

### Features

- **platform**: Publish searchable admin activity history
  ([#2020](https://github.com/ditto-assistant/ditto-subnet/pull/2020),
  [`709ff9d`](https://github.com/ditto-assistant/ditto-subnet/commit/709ff9dc2ff705337aba0032a36e9b67c8566b0f))


## v0.281.4 (2026-09-19)

### Bug Fixes

- **platform**: Allow one more conversation reservation
  ([#2017](https://github.com/ditto-assistant/ditto-subnet/pull/2017),
  [`ceead6f`](https://github.com/ditto-assistant/ditto-subnet/commit/ceead6f124a860efcba2dd0100ca8272b766ac46))


## v0.281.3 (2026-09-18)

### Bug Fixes

- **platform**: Authorize one audited conversation retry
  ([#2016](https://github.com/ditto-assistant/ditto-subnet/pull/2016),
  [`2969735`](https://github.com/ditto-assistant/ditto-subnet/commit/296973556b4a0efeef687919a1f578a80b0813bc))


## v0.281.2 (2026-09-18)

### Bug Fixes

- **screener**: Accept conversation text parts and retain failures
  ([#2012](https://github.com/ditto-assistant/ditto-subnet/pull/2012),
  [`fdc0327`](https://github.com/ditto-assistant/ditto-subnet/commit/fdc03270b6952f02962db414d4eda34b753ddb50))


## v0.281.1 (2026-09-18)

### Bug Fixes

- **screener**: Connect the isolated conversation runtime
  ([#2009](https://github.com/ditto-assistant/ditto-subnet/pull/2009),
  [`91dd164`](https://github.com/ditto-assistant/ditto-subnet/commit/91dd16443b08a4d148e8608ad9fd6aa24d72e080))


## v0.281.0 (2026-09-18)

### Features

- **screener**: Add bounded conversation memory assessments in shadow mode
  ([#2006](https://github.com/ditto-assistant/ditto-subnet/pull/2006),
  [`8bee0c5`](https://github.com/ditto-assistant/ditto-subnet/commit/8bee0c59e7c28f2732efd18975bcd673c61f8f8a))


## v0.280.1 (2026-09-18)

### Bug Fixes

- **screener**: Strengthen review prompts and draft policy v14
  ([#2001](https://github.com/ditto-assistant/ditto-subnet/pull/2001),
  [`6f08236`](https://github.com/ditto-assistant/ditto-subnet/commit/6f08236cabdc422163cb2b8ea65e6b3821e2bdee))


## v0.280.0 (2026-09-18)

### Features

- **platform**: Show pending source disclosures with release dates
  ([#1996](https://github.com/ditto-assistant/ditto-subnet/pull/1996),
  [`2c50dcc`](https://github.com/ditto-assistant/ditto-subnet/commit/2c50dccdfd191df42863508f654f99a0abcae95d))


## v0.279.1 (2026-09-18)

### Bug Fixes

- **screener**: Stop forcing ZDR provider routing
  ([#1997](https://github.com/ditto-assistant/ditto-subnet/pull/1997),
  [`c38c13f`](https://github.com/ditto-assistant/ditto-subnet/commit/c38c13f85797cb705f6675f862e8d26d9dd9fb47))


## v0.279.0 (2026-09-18)

### Bug Fixes

- Match private protected values at token boundaries
  ([#1991](https://github.com/ditto-assistant/ditto-subnet/pull/1991),
  [`7bd1ed0`](https://github.com/ditto-assistant/ditto-subnet/commit/7bd1ed04ed46b838f4d0738d1cc2288d6adba13c))

- Recover complete private benchmark receipt checkpoints
  ([#1978](https://github.com/ditto-assistant/ditto-subnet/pull/1978),
  [`8fdfacd`](https://github.com/ditto-assistant/ditto-subnet/commit/8fdfacd7f8f4724c9d6fa7a4bb29f345212c3e97))

- Recover sparse v13 cross-user anchors
  ([#1977](https://github.com/ditto-assistant/ditto-subnet/pull/1977),
  [`50c455b`](https://github.com/ditto-assistant/ditto-subnet/commit/50c455b8441c1a1d3bce293b86ccc7d4116e5078))

- **bench**: Attribute V13 tool inference to its case
  ([#1976](https://github.com/ditto-assistant/ditto-subnet/pull/1976),
  [`97c788b`](https://github.com/ditto-assistant/ditto-subnet/commit/97c788b21f1d548760079931f8e11d23cd7af1f1))

- **bench**: Complete V13 public qualification controls
  ([#1969](https://github.com/ditto-assistant/ditto-subnet/pull/1969),
  [`323594a`](https://github.com/ditto-assistant/ditto-subnet/commit/323594ada5be7ee333e65d00b4eb4b140bec499d))

- **bench**: Expand wire-visible V13 public tool controls
  ([#1963](https://github.com/ditto-assistant/ditto-subnet/pull/1963),
  [`8e2841c`](https://github.com/ditto-assistant/ditto-subnet/commit/8e2841cfe8ec880ff6ddd223fd02c0ba012caa0b))

- **bench**: Recover bounded private generation failures
  ([#1973](https://github.com/ditto-assistant/ditto-subnet/pull/1973),
  [`e6d9cfb`](https://github.com/ditto-assistant/ditto-subnet/commit/e6d9cfbeff9e62aa8f0c07811a3fb852ad52d461))

- **bench**: Reject overlapping probe training and evaluation seeds
  ([#1971](https://github.com/ditto-assistant/ditto-subnet/pull/1971),
  [`c3a8068`](https://github.com/ditto-assistant/ditto-subnet/commit/c3a8068e6817c276ab7a22f7750de5d834c13712))

- **bench**: Reject private artifacts with altered protected contexts
  ([#1968](https://github.com/ditto-assistant/ditto-subnet/pull/1968),
  [`dffbe1f`](https://github.com/ditto-assistant/ditto-subnet/commit/dffbe1f51cde2450fdc4639884d2384b1a54167b))

- **datagen**: Recover v13 isolation wording safely
  ([#1992](https://github.com/ditto-assistant/ditto-subnet/pull/1992),
  [`9c7f27a`](https://github.com/ditto-assistant/ditto-subnet/commit/9c7f27a72d540e348fa3a214ac2db31a821e30d0))

### Features

- **bench**: Add private surface integrity foundation
  ([#1949](https://github.com/ditto-assistant/ditto-subnet/pull/1949),
  [`2dbaba7`](https://github.com/ditto-assistant/ditto-subnet/commit/2dbaba7a89af86b0785d3d31c1d782b499736336))

- **bench**: Fail closed on unqualified public parser controls
  ([#1958](https://github.com/ditto-assistant/ditto-subnet/pull/1958),
  [`d1882b0`](https://github.com/ditto-assistant/ditto-subnet/commit/d1882b0d38e3d418df732dbf46ee9fbe3d209c17))

- **bench**: Guard private producer inference spending
  ([#1970](https://github.com/ditto-assistant/ditto-subnet/pull/1970),
  [`e11de0a`](https://github.com/ditto-assistant/ditto-subnet/commit/e11de0a6b999d35dba525fc2228d929386887dd2))

- **datagen**: Produce private surfaces with independent semantic validation
  ([#1954](https://github.com/ditto-assistant/ditto-subnet/pull/1954),
  [`5f29ce5`](https://github.com/ditto-assistant/ditto-subnet/commit/5f29ce509ebbb1d6e6180fef7151718f7a01f025))

- **platform**: Fence durable private dataset preparation
  ([#1955](https://github.com/ditto-assistant/ditto-subnet/pull/1955),
  [`90e6bdc`](https://github.com/ditto-assistant/ditto-subnet/commit/90e6bdc063fb3d35492396611205bf8eed706b2d))

- **platform**: Pin immutable private benchmark datasets
  ([#1950](https://github.com/ditto-assistant/ditto-subnet/pull/1950),
  [`5dd5974`](https://github.com/ditto-assistant/ditto-subnet/commit/5dd5974e2d8f6fbce482c0025561c8da0f65621f))

- **platform**: Prepare private V13 leases without public fallback
  ([#1957](https://github.com/ditto-assistant/ditto-subnet/pull/1957),
  [`0749f68`](https://github.com/ditto-assistant/ditto-subnet/commit/0749f68059d93c3909c10c814ee581209b970e0e))

- **platform**: Run fenced private dataset producer workers
  ([#1956](https://github.com/ditto-assistant/ditto-subnet/pull/1956),
  [`846c77c`](https://github.com/ditto-assistant/ditto-subnet/commit/846c77c53aeff0a5f3950de83b0d1180fc622ad8))

- **scorer**: Execute pinned private v13 artifacts
  ([#1952](https://github.com/ditto-assistant/ditto-subnet/pull/1952),
  [`ae5b7fd`](https://github.com/ditto-assistant/ditto-subnet/commit/ae5b7fd13d6a5e86909ebe010c3e3504e253058a))

- **validator**: Deliver private benchmark artifacts under signed leases
  ([#1953](https://github.com/ditto-assistant/ditto-subnet/pull/1953),
  [`baf9bd1`](https://github.com/ditto-assistant/ditto-subnet/commit/baf9bd1154d849b0c3f2b4859571a8f911b24838))


## v0.278.2 (2026-09-18)

### Bug Fixes

- Reconcile source payouts before archive scanning
  ([#1990](https://github.com/ditto-assistant/ditto-subnet/pull/1990),
  [`07dc7f4`](https://github.com/ditto-assistant/ditto-subnet/commit/07dc7f4036214043de9768091eda51d650208fc4))


## v0.278.1 (2026-09-18)

### Bug Fixes

- Compare Pylon receipt accounts by public key
  ([#1989](https://github.com/ditto-assistant/ditto-subnet/pull/1989),
  [`56d9b7c`](https://github.com/ditto-assistant/ditto-subnet/commit/56d9b7cf54788490d2d3a7049807cda2394afd8f))


## v0.278.0 (2026-09-18)

### Features

- **validator**: Diagnose missing source emission receipts
  ([#1987](https://github.com/ditto-assistant/ditto-subnet/pull/1987),
  [`a430160`](https://github.com/ditto-assistant/ditto-subnet/commit/a4301607ca788eb287a5e8d608905a81e6b3577a))


## v0.277.6 (2026-09-18)

### Bug Fixes

- **platform**: Accept validator receipt signature prefix
  ([#1988](https://github.com/ditto-assistant/ditto-subnet/pull/1988),
  [`a7fbe57`](https://github.com/ditto-assistant/ditto-subnet/commit/a7fbe5765d6cb20cc2a48885b46571c536def4ec))


## v0.277.5 (2026-09-18)

### Bug Fixes

- **platform**: Attribute initialization reveals before payouts
  ([#1975](https://github.com/ditto-assistant/ditto-subnet/pull/1975),
  [`82f63e6`](https://github.com/ditto-assistant/ditto-subnet/commit/82f63e665481df4403913e71ef0bf32ca6bd46cc))


## v0.277.4 (2026-09-18)

### Bug Fixes

- **platform**: Admit audited Subtensor v466 source receipts
  ([#1974](https://github.com/ditto-assistant/ditto-subnet/pull/1974),
  [`a58e24e`](https://github.com/ditto-assistant/ditto-subnet/commit/a58e24efbbedbbf38635753c6715c0e4165f0d5a))


## v0.277.3 (2026-09-18)

### Bug Fixes

- **platform**: Accept SCALE tuple events in payout provenance
  ([#1972](https://github.com/ditto-assistant/ditto-subnet/pull/1972),
  [`ad1930b`](https://github.com/ditto-assistant/ditto-subnet/commit/ad1930b6087c10db2f4457fcabb4cfbdd4a083ae))


## v0.277.2 (2026-09-17)

### Bug Fixes

- **platform**: Bind source disclosure to paid submission receipts
  ([#1965](https://github.com/ditto-assistant/ditto-subnet/pull/1965),
  [`756b7ef`](https://github.com/ditto-assistant/ditto-subnet/commit/756b7ef26804c2e39eb8bb4992eb7f9ee000302e))


## v0.277.1 (2026-09-17)

### Bug Fixes

- Keep v13 effort prompts coupled to graded intent
  ([#1967](https://github.com/ditto-assistant/ditto-subnet/pull/1967),
  [`ef7da1e`](https://github.com/ditto-assistant/ditto-subnet/commit/ef7da1ed01c37f895e32a34cc078ee01832f9319))


## v0.277.0 (2026-09-17)

### Bug Fixes

- **bench**: Bind prelaunch V13 restraint requests to visible contexts
  ([#1964](https://github.com/ditto-assistant/ditto-subnet/pull/1964),
  [`dde979a`](https://github.com/ditto-assistant/ditto-subnet/commit/dde979af0c4ae7af628d2d1982242debbcfc05cb))

- **model-relay**: Never ship a trace artifact that is not a zstd frame
  ([#1553](https://github.com/ditto-assistant/ditto-subnet/pull/1553),
  [`913cdec`](https://github.com/ditto-assistant/ditto-subnet/commit/913cdec737f594b22c6fcd86abecd842aced2e6d))

### Features

- **dittobench-api**: Validator-minted case URLs attribute concurrent /run
  ([#1491](https://github.com/ditto-assistant/ditto-subnet/pull/1491),
  [`13321fe`](https://github.com/ditto-assistant/ditto-subnet/commit/13321fedd3780cf33f20f95993e97fd5fa840ad1))


## v0.276.2 (2026-09-17)

### Bug Fixes

- **screening**: Restore detailed miner review feedback
  ([#1962](https://github.com/ditto-assistant/ditto-subnet/pull/1962),
  [`b4f7621`](https://github.com/ditto-assistant/ditto-subnet/commit/b4f76215b06d065f3fdc426a8a8c8ad0ac7f0f4e))


## v0.276.1 (2026-09-17)

### Bug Fixes

- **dashboard**: Prioritize screening outcomes over retained scores
  ([#1960](https://github.com/ditto-assistant/ditto-subnet/pull/1960),
  [`10111ef`](https://github.com/ditto-assistant/ditto-subnet/commit/10111ef2fd8a70c3e1733f7fb979694b50458f46))

- **screener**: Accept Platform reviewer budgets across consumers
  ([#1959](https://github.com/ditto-assistant/ditto-subnet/pull/1959),
  [`d9cce4d`](https://github.com/ditto-assistant/ditto-subnet/commit/d9cce4d16c8310ee6cbcb4b889fd98d311b50d15))


## v0.276.0 (2026-09-17)

### Features

- **platform**: Top-five integrity double-check on a stronger reviewer posture
  ([#1946](https://github.com/ditto-assistant/ditto-subnet/pull/1946),
  [`efc3d3a`](https://github.com/ditto-assistant/ditto-subnet/commit/efc3d3a39d89acfbb19115078658f825b952e76f))


## v0.275.0 (2026-09-17)

### Features

- **screener**: Fingerprint the public keep/declarative-preference compiler
  ([#1947](https://github.com/ditto-assistant/ditto-subnet/pull/1947),
  [`a7e2dce`](https://github.com/ditto-assistant/ditto-subnet/commit/a7e2dce5d7adf30ee41cac71a78d1f3df18e77e2))


## v0.274.1 (2026-09-17)

### Bug Fixes

- **security**: Revoke Brian operator access
  ([#1945](https://github.com/ditto-assistant/ditto-subnet/pull/1945),
  [`75e0991`](https://github.com/ditto-assistant/ditto-subnet/commit/75e0991e2daf488127e4f38575915d8def73c748))


## v0.274.0 (2026-09-16)

### Features

- **coding**: Derive and launch-check hosted-v2 task profiles
  ([#1865](https://github.com/ditto-assistant/ditto-subnet/pull/1865),
  [`1dcea85`](https://github.com/ditto-assistant/ditto-subnet/commit/1dcea85298034ffabcf0836527261a9aec20c5d7))

- **infra**: Default-off native coding PostgreSQL environment materialization
  ([#1888](https://github.com/ditto-assistant/ditto-subnet/pull/1888),
  [`127126d`](https://github.com/ditto-assistant/ditto-subnet/commit/127126dd325d09b73f9dc987dfc5baeb42b4e45f))

- **infra**: Stable custody install and per-run native-v2 custody lifecycle
  ([#1860](https://github.com/ditto-assistant/ditto-subnet/pull/1860),
  [`137e574`](https://github.com/ditto-assistant/ditto-subnet/commit/137e574d815b039c3995ae404978f2bb6e7cc5c9))


## v0.273.1 (2026-09-16)

### Bug Fixes

- Preserve v13 claim evidence in signed report wire format
  ([#1944](https://github.com/ditto-assistant/ditto-subnet/pull/1944),
  [`bcd7337`](https://github.com/ditto-assistant/ditto-subnet/commit/bcd733721d50012f5cca3f20d50c1d536b2675b5))


## v0.273.0 (2026-09-16)

### Documentation

- Route Backroom reviews to the applicable v13 policy
  ([#1942](https://github.com/ditto-assistant/ditto-subnet/pull/1942),
  [`e4efec3`](https://github.com/ditto-assistant/ditto-subnet/commit/e4efec389ec03341ef3d71665dd36352d4d2ddb5))

### Features

- **bench**: Integrate the v13 pre-activation contract
  ([#1937](https://github.com/ditto-assistant/ditto-subnet/pull/1937),
  [`e1a8fa2`](https://github.com/ditto-assistant/ditto-subnet/commit/e1a8fa2b786143d4c74c57277d75a1cb57a9d4fb))

- **platform**: Add isolated singleton benchmark canary leases
  ([#1943](https://github.com/ditto-assistant/ditto-subnet/pull/1943),
  [`f1e067d`](https://github.com/ditto-assistant/ditto-subnet/commit/f1e067d4f6084a5b963cc2b46a476faea87db4d4))


## v0.272.0 (2026-09-16)

### Features

- **bench**: Integrate v13 tool semantics and assertion-aware effects
  ([#1872](https://github.com/ditto-assistant/ditto-subnet/pull/1872),
  [`554a90a`](https://github.com/ditto-assistant/ditto-subnet/commit/554a90aa88079e54752ca84fa5b7e55accfd8e20))


## v0.271.0 (2026-09-16)

### Features

- **datagen**: Integrate v13 typed claims and assertion-aware grading
  ([#1936](https://github.com/ditto-assistant/ditto-subnet/pull/1936),
  [`52b48f2`](https://github.com/ditto-assistant/ditto-subnet/commit/52b48f28d37522a10c09d3f3ba494dc13591794a))


## v0.270.0 (2026-09-16)

### Features

- **datagen**: V13 event programs, family compiler v2, injection cases
  ([#1862](https://github.com/ditto-assistant/ditto-subnet/pull/1862),
  [`eccbb6e`](https://github.com/ditto-assistant/ditto-subnet/commit/eccbb6e1cd6a6489dff010498860cdd22454b3bc))


## v0.269.0 (2026-09-16)

### Features

- **datagen**: Add bench v13 plumbing and grader-only protocol types
  ([#1861](https://github.com/ditto-assistant/ditto-subnet/pull/1861),
  [`7124d13`](https://github.com/ditto-assistant/ditto-subnet/commit/7124d136ec20b9f1e0afee74e84f369399f2d56b))

- **datagen**: V13 grammars, typo projector v2, and salted surface pass
  ([#1863](https://github.com/ditto-assistant/ditto-subnet/pull/1863),
  [`b3d7d92`](https://github.com/ditto-assistant/ditto-subnet/commit/b3d7d92b31d5e1d35a6c3a6a8134f19bf0d929a7))


## v0.268.1 (2026-09-15)

### Bug Fixes

- **backroom**: Accept policy v13 invariant assessments
  ([#1931](https://github.com/ditto-assistant/ditto-subnet/pull/1931),
  [`6f6e9e6`](https://github.com/ditto-assistant/ditto-subnet/commit/6f6e9e6f35e39082d3607ca7d79b2acca4452931))


## v0.268.0 (2026-09-15)

### Features

- Make the SN118 router shadow track score LIVE end-to-end (replay default + offload seam, published
  ledger, leaderboard shadow badge)
  ([#1917](https://github.com/ditto-assistant/ditto-subnet/pull/1917),
  [`f88f259`](https://github.com/ditto-assistant/ditto-subnet/commit/f88f259f3fcedad7a40c4b9c50922d4a64374c49))


## v0.267.7 (2026-09-15)

### Bug Fixes

- **screener**: Communicate remaining shadow request deadline
  ([#1922](https://github.com/ditto-assistant/ditto-subnet/pull/1922),
  [`e5aad9f`](https://github.com/ditto-assistant/ditto-subnet/commit/e5aad9f233767f11849da8d351f6541b9adc9880))


## v0.267.6 (2026-09-15)

### Bug Fixes

- **screener**: Tighten shadow fan-out discovery and adjudication
  ([#1918](https://github.com/ditto-assistant/ditto-subnet/pull/1918),
  [`ada9d60`](https://github.com/ditto-assistant/ditto-subnet/commit/ada9d604872a4492a16523b9efc94ee8e9fdfead))


## v0.267.5 (2026-09-14)

### Bug Fixes

- **screener**: Keep malformed adjudication out of tool replay
  ([#1916](https://github.com/ditto-assistant/ditto-subnet/pull/1916),
  [`910bc9f`](https://github.com/ditto-assistant/ditto-subnet/commit/910bc9fcab5bca268c75674949072bb968179154))


## v0.267.4 (2026-09-14)

### Bug Fixes

- **screener**: Honor official opaque provenance in v13
  ([#1914](https://github.com/ditto-assistant/ditto-subnet/pull/1914),
  [`f99f528`](https://github.com/ditto-assistant/ditto-subnet/commit/f99f52840da18059a69b10ae26c5ce96488fe4fa))


## v0.267.3 (2026-09-14)

### Bug Fixes

- **screener**: Bound shadow invariant summaries for policy 13
  ([#1910](https://github.com/ditto-assistant/ditto-subnet/pull/1910),
  [`f5512ac`](https://github.com/ditto-assistant/ditto-subnet/commit/f5512ac417e3cbcdc0f09e078cb9058ad29cd11d))


## v0.267.2 (2026-09-14)

### Bug Fixes

- **screener**: Recover malformed shadow adjudication arguments
  ([#1907](https://github.com/ditto-assistant/ditto-subnet/pull/1907),
  [`5f84f37`](https://github.com/ditto-assistant/ditto-subnet/commit/5f84f37742c1bf29e89ea4e2a8172625eb74db9c))


## v0.267.1 (2026-09-14)

### Bug Fixes

- **screener**: Honor bounded shadow request deadlines
  ([#1906](https://github.com/ditto-assistant/ditto-subnet/pull/1906),
  [`62d4b60`](https://github.com/ditto-assistant/ditto-subnet/commit/62d4b60635b08b895c5631eab5e39681444a663c))

- **screener**: Require final adjudication for every shadow review
  ([#1903](https://github.com/ditto-assistant/ditto-subnet/pull/1903),
  [`2dc361b`](https://github.com/ditto-assistant/ditto-subnet/commit/2dc361b8a57deffb4deb4d02bd60cb10e1569f51))

- **screener**: Restore four persistent workers
  ([#1890](https://github.com/ditto-assistant/ditto-subnet/pull/1890),
  [`17e4d1e`](https://github.com/ditto-assistant/ditto-subnet/commit/17e4d1ea69c878e8a639e1842addef88e929469c))

### Documentation

- Correct the miner evaluation fee to the live 0.1 TAO
  ([#1894](https://github.com/ditto-assistant/ditto-subnet/pull/1894),
  [`cbb43fd`](https://github.com/ditto-assistant/ditto-subnet/commit/cbb43fdd672384e2777a6e732ed33f4969ef2f09))


## v0.267.0 (2026-09-14)

### Features

- **platform**: Publish screening policy v13 as activation-ready
  ([#1891](https://github.com/ditto-assistant/ditto-subnet/pull/1891),
  [`6377491`](https://github.com/ditto-assistant/ditto-subnet/commit/6377491812e792f7d02c64eae5f5eef972793ef6))


## v0.266.1 (2026-09-14)

### Bug Fixes

- **screener**: Unblock bounded fanout shadow rollout
  ([#1900](https://github.com/ditto-assistant/ditto-subnet/pull/1900),
  [`b8f8846`](https://github.com/ditto-assistant/ditto-subnet/commit/b8f8846c5979fe8f2f696efc853908a7a469d9ae))


## v0.266.0 (2026-09-14)

### Features

- **screener**: Add bounded two-stage fanout shadow pilot
  ([#1893](https://github.com/ditto-assistant/ditto-subnet/pull/1893),
  [`aaea7e8`](https://github.com/ditto-assistant/ditto-subnet/commit/aaea7e8ec1997aae8888875de589916aae99af33))


## v0.265.1 (2026-09-14)

### Bug Fixes

- **screener**: Avoid claim lock convoys
  ([`5748b29`](https://github.com/ditto-assistant/ditto-subnet/commit/5748b290f92449b0f3f79fdb3b8260e54c34f3fc))


## v0.265.0 (2026-09-14)

### Features

- **backroom**: Batch ATH rulings tool with preview and guarded execute
  ([#1875](https://github.com/ditto-assistant/ditto-subnet/pull/1875),
  [`d237b87`](https://github.com/ditto-assistant/ditto-subnet/commit/d237b87a273cdca78380efb35cc2f3fbd4b366a0))


## v0.264.0 (2026-09-14)

### Bug Fixes

- Restore two screeners and avoid rate-limited provider preference
  ([#1878](https://github.com/ditto-assistant/ditto-subnet/pull/1878),
  [`4bb7601`](https://github.com/ditto-assistant/ditto-subnet/commit/4bb760199c25730b56efcae44346ed186a35fd1f))

- **platform**: Confirm king weights from the public cache
  ([#1877](https://github.com/ditto-assistant/ditto-subnet/pull/1877),
  [`d75c13c`](https://github.com/ditto-assistant/ditto-subnet/commit/d75c13cb5ea47de2e388c5ecda5507c29a815e6b))

- **screener**: Allow bounded reasoning time for final verdict
  ([#1886](https://github.com/ditto-assistant/ditto-subnet/pull/1886),
  [`77b09f4`](https://github.com/ditto-assistant/ditto-subnet/commit/77b09f4f4889620b34fd3c9a6dbb848029613d59))

### Chores

- **tests**: Unblock screener release formatting gate
  ([#1879](https://github.com/ditto-assistant/ditto-subnet/pull/1879),
  [`0ceee76`](https://github.com/ditto-assistant/ditto-subnet/commit/0ceee76999e08619a8bdc6f8fd233a21d0bd5acf))

### Documentation

- **skills**: Record the 2026-09 LongMem shadow rollout and its reusable boundaries
  ([#1874](https://github.com/ditto-assistant/ditto-subnet/pull/1874),
  [`9d3b6f5`](https://github.com/ditto-assistant/ditto-subnet/commit/9d3b6f5ef7ee01da3ec38ee38e552f9fbe7f455d))

### Features

- **platform**: Pin the validator ledger once per chain epoch
  ([#1766](https://github.com/ditto-assistant/ditto-subnet/pull/1766),
  [`5c04ffd`](https://github.com/ditto-assistant/ditto-subnet/commit/5c04ffdb9a1fa7fa082d074c7c789fb9b9ae86c4))

- **validator**: Defend the KOTH crown from the served incumbent
  ([#1767](https://github.com/ditto-assistant/ditto-subnet/pull/1767),
  [`9c7de98`](https://github.com/ditto-assistant/ditto-subnet/commit/9c7de9882ad4b681d6144c001efedd608e8d898e))

- **validator**: Report the folded epoch pin and match vectors to it
  ([#1775](https://github.com/ditto-assistant/ditto-subnet/pull/1775),
  [`6e7c530`](https://github.com/ditto-assistant/ditto-subnet/commit/6e7c530db5264964cb40afe5f0719eec0df74112))


## v0.263.1 (2026-09-14)

### Bug Fixes

- **screener**: Preserve rootless user hierarchy in CI partition
  ([#1869](https://github.com/ditto-assistant/ditto-subnet/pull/1869),
  [`7127a53`](https://github.com/ditto-assistant/ditto-subnet/commit/7127a539c4c2c0d74ec7686d5a16201c5179b138))


## v0.263.0 (2026-09-13)

### Chores

- **coding**: Retire the phase-6 canary helper route
  ([#1822](https://github.com/ditto-assistant/ditto-subnet/pull/1822),
  [`6e63bc7`](https://github.com/ditto-assistant/ditto-subnet/commit/6e63bc7efb75b53b84265d5d2b7ade17dfe663db))

### Documentation

- **github**: Record that a conflicting PR runs no workflows
  ([#1821](https://github.com/ditto-assistant/ditto-subnet/pull/1821),
  [`f2cc7cd`](https://github.com/ditto-assistant/ditto-subnet/commit/f2cc7cd0c12f105e22f9a978c5b99ca420d91d9f))

### Features

- **preview**: Explain a skipped dashboard preview on the PR
  ([#1820](https://github.com/ditto-assistant/ditto-subnet/pull/1820),
  [`e387c88`](https://github.com/ditto-assistant/ditto-subnet/commit/e387c8810a6c623d54f5e28b5ff72e85d371f274))


## v0.262.0 (2026-09-13)

### Features

- **platform**: Search submissions and miners by UID
  ([#1819](https://github.com/ditto-assistant/ditto-subnet/pull/1819),
  [`680394e`](https://github.com/ditto-assistant/ditto-subnet/commit/680394eea439b8ad7791c18a51ce245d32e6be05))


## v0.261.1 (2026-09-13)

### Bug Fixes

- **screener**: Preserve graceful drains and bound primary admission
  ([#1818](https://github.com/ditto-assistant/ditto-subnet/pull/1818),
  [`e5f4b00`](https://github.com/ditto-assistant/ditto-subnet/commit/e5f4b00c6d202b56937af1574e85dd57f73e4fd6))


## v0.261.0 (2026-09-13)

### Features

- Bound primary screener resources for isolated CI capacity
  ([#1817](https://github.com/ditto-assistant/ditto-subnet/pull/1817),
  [`e21aa59`](https://github.com/ditto-assistant/ditto-subnet/commit/e21aa593345e751d84586486e2653ca11d40fc5a))


## v0.260.2 (2026-09-13)

### Bug Fixes

- **relay**: Allow router.heyditto.ai as the Ditto Router upstream; correct the Ansible default path
  ([#1814](https://github.com/ditto-assistant/ditto-subnet/pull/1814),
  [`f2727cb`](https://github.com/ditto-assistant/ditto-subnet/commit/f2727cbc43e07082f126dfeb236f7eb7f8721965))


## v0.260.1 (2026-09-13)

### Bug Fixes

- **infra**: Assert evidence key prefix with a boolean test
  ([#1812](https://github.com/ditto-assistant/ditto-subnet/pull/1812),
  [`8cc3251`](https://github.com/ditto-assistant/ditto-subnet/commit/8cc3251eebeb855859c6e07a513d4d2ed237fb03))

- **platform**: Show official composite on family expander
  ([#1811](https://github.com/ditto-assistant/ditto-subnet/pull/1811),
  [`72dfe2a`](https://github.com/ditto-assistant/ditto-subnet/commit/72dfe2a91bf2cd9f95e26acb0dca0c0a815b6dc9))


## v0.260.0 (2026-09-13)

### Features

- **platform**: Land-inactive plumbing to activate Sign in with Ditto and the Ditto Router upstream
  ([#1809](https://github.com/ditto-assistant/ditto-subnet/pull/1809),
  [`7504f74`](https://github.com/ditto-assistant/ditto-subnet/commit/7504f740413cc940964d3829659c928f804f226e))


## v0.259.0 (2026-09-13)

### Features

- **platform**: Link miner hotkeys to Ditto accounts with Sign in with Ditto, Ditto Router upstream
  and Feedback Track plumbing ([#1805](https://github.com/ditto-assistant/ditto-subnet/pull/1805),
  [`63f0378`](https://github.com/ditto-assistant/ditto-subnet/commit/63f0378b0b29645625dca9c683539618037550f4))


## v0.258.3 (2026-09-13)

### Bug Fixes

- **longmemeval**: Clamp reader completion over-ask to the frozen bound
  ([#1806](https://github.com/ditto-assistant/ditto-subnet/pull/1806),
  [`c7e311a`](https://github.com/ditto-assistant/ditto-subnet/commit/c7e311a9a11053d0187b3bb16f5e163f25586cdc))


## v0.258.2 (2026-09-12)

### Bug Fixes

- **dittobench**: Surface received LongMem harness failures behind a completed official zero
  ([#1804](https://github.com/ditto-assistant/ditto-subnet/pull/1804),
  [`de9c6aa`](https://github.com/ditto-assistant/ditto-subnet/commit/de9c6aa9dd6d81e254e18a66016f607b2fb11a22))


## v0.258.1 (2026-09-12)

### Bug Fixes

- **platform**: Report whether the pinned confirmation profile is installed
  ([#1803](https://github.com/ditto-assistant/ditto-subnet/pull/1803),
  [`6bd3e88`](https://github.com/ditto-assistant/ditto-subnet/commit/6bd3e88982e269a773528bd321487b94c1293f8d))


## v0.258.0 (2026-09-12)

### Features

- **screener**: Restructure policy v13 as a strict two-outcome contract
  ([`cd1ae1a`](https://github.com/ditto-assistant/ditto-subnet/commit/cd1ae1ae180c2ab61e5bf9a7bd9e3c411c0366c0))


## v0.257.2 (2026-09-11)

### Bug Fixes

- **infra**: Scope delegated Hippius probe authority
  ([#1799](https://github.com/ditto-assistant/ditto-subnet/pull/1799),
  [`58181cc`](https://github.com/ditto-assistant/ditto-subnet/commit/58181cc4da9f750e3fbfc854172c425dcc3cf553))


## v0.257.1 (2026-09-11)

### Bug Fixes

- **coding**: Make direct Luna practice resilient
  ([#1798](https://github.com/ditto-assistant/ditto-subnet/pull/1798),
  [`72f115e`](https://github.com/ditto-assistant/ditto-subnet/commit/72f115ee48f70291e32803960b08a1ff5011a553))


## v0.257.0 (2026-09-11)

### Features

- **coding**: Add public v2 harness practice runner
  ([#1797](https://github.com/ditto-assistant/ditto-subnet/pull/1797),
  [`35ef4cb`](https://github.com/ditto-assistant/ditto-subnet/commit/35ef4cba75da13b4d656a7040d46d2bd75b78a5e))


## v0.256.0 (2026-09-11)

### Features

- **dashboard**: Show coding shadow in pipeline
  ([#1796](https://github.com/ditto-assistant/ditto-subnet/pull/1796),
  [`94b49c5`](https://github.com/ditto-assistant/ditto-subnet/commit/94b49c53ffd9d6cb86fe57d0d13ec5a66892b6f3))


## v0.255.0 (2026-09-11)

### Features

- **dashboard**: Add coding shadow coverage controls
  ([#1795](https://github.com/ditto-assistant/ditto-subnet/pull/1795),
  [`eb73680`](https://github.com/ditto-assistant/ditto-subnet/commit/eb736805d847cf674fca2a32bf610f4e5af4a76e))


## v0.254.0 (2026-09-10)

### Features

- **backroom**: Add coding control plane
  ([#1785](https://github.com/ditto-assistant/ditto-subnet/pull/1785),
  [`ee07b75`](https://github.com/ditto-assistant/ditto-subnet/commit/ee07b7539447b58317719207712f255449a4ab37))

- **dashboard**: Show coding shadow scores
  ([#1786](https://github.com/ditto-assistant/ditto-subnet/pull/1786),
  [`37ced8d`](https://github.com/ditto-assistant/ditto-subnet/commit/37ced8d1e91b84ebca878ffb5aeab2ac81cae721))

- **preview**: Bake an sn118-preview-base image so previews boot warm
  ([#1773](https://github.com/ditto-assistant/ditto-subnet/pull/1773),
  [`c712167`](https://github.com/ditto-assistant/ditto-subnet/commit/c712167295fd43cb0db9770a9348d681857c7e25))


## v0.253.1 (2026-09-10)

### Bug Fixes

- **dashboard**: Clamp submission evidence and anchor rows on the miner
  ([#1780](https://github.com/ditto-assistant/ditto-subnet/pull/1780),
  [`2e33064`](https://github.com/ditto-assistant/ditto-subnet/commit/2e330644c77d4194f1cf106cef960592664af1c1))


## v0.253.0 (2026-09-10)

### Features

- **backroom**: Add apply_copy_court_settings MCP tool
  ([#1784](https://github.com/ditto-assistant/ditto-subnet/pull/1784),
  [`0cb9f36`](https://github.com/ditto-assistant/ditto-subnet/commit/0cb9f363188212ff42f81ad5542839d2857605cf))


## v0.252.0 (2026-09-10)

### Features

- **platform**: Triage copy holds with a shadow court
  ([#1779](https://github.com/ditto-assistant/ditto-subnet/pull/1779),
  [`3b57085`](https://github.com/ditto-assistant/ditto-subnet/commit/3b57085f20413b5f51f7ac5f653b72cf5161933c))


## v0.251.0 (2026-09-10)

### Bug Fixes

- **coding**: Tolerate protected probe credentials
  ([#1774](https://github.com/ditto-assistant/ditto-subnet/pull/1774),
  [`ccc925c`](https://github.com/ditto-assistant/ditto-subnet/commit/ccc925ccf8f26b2bb91e1f487ebdc8e2cc1fae60))

- **dashboard**: Keep board avatars on their agent's name line
  ([#1782](https://github.com/ditto-assistant/ditto-subnet/pull/1782),
  [`278a380`](https://github.com/ditto-assistant/ditto-subnet/commit/278a38004f170d7c943826fb7d291c55749db438))

- **infra**: Canonicalize native custody receipt
  ([#1781](https://github.com/ditto-assistant/ditto-subnet/pull/1781),
  [`ddabc80`](https://github.com/ditto-assistant/ditto-subnet/commit/ddabc804d1c7e35d20b4417d324c773968a74747))

- **infra**: Retain full custody account facts
  ([#1778](https://github.com/ditto-assistant/ditto-subnet/pull/1778),
  [`c0ea2a1`](https://github.com/ditto-assistant/ditto-subnet/commit/c0ea2a14f65f230490a142ace2306ed60da2cb4f))

### Features

- **infra**: Bootstrap native coding RSA custody
  ([#1776](https://github.com/ditto-assistant/ditto-subnet/pull/1776),
  [`be14c6e`](https://github.com/ditto-assistant/ditto-subnet/commit/be14c6e4b3c333a2e98367bec3a949109506c58c))


## v0.250.0 (2026-09-10)

### Bug Fixes

- **ansible**: Fail the converge when a team member has no SSH key
  ([#1761](https://github.com/ditto-assistant/ditto-subnet/pull/1761),
  [`354e4d5`](https://github.com/ditto-assistant/ditto-subnet/commit/354e4d5b6b29bfbfb309290a07601cfce5b6707d))

- **preview**: Dispatch stack previews by hand and stop the slot leak
  ([#1772](https://github.com/ditto-assistant/ditto-subnet/pull/1772),
  [`2e8b37c`](https://github.com/ditto-assistant/ditto-subnet/commit/2e8b37c0331ce30c5c147d6981562d3d7fc33751))

### Chores

- **deps**: Bump six pinned GitHub Actions to verified upstream tags
  ([#1749](https://github.com/ditto-assistant/ditto-subnet/pull/1749),
  [`ccb0395`](https://github.com/ditto-assistant/ditto-subnet/commit/ccb0395e81185e2f08ba48123fd88044abf017ff))

### Features

- **coding**: Add protected Hippius capability probe
  ([#1771](https://github.com/ditto-assistant/ditto-subnet/pull/1771),
  [`f430c20`](https://github.com/ditto-assistant/ditto-subnet/commit/f430c20850f54029ceaf2e3466370f36904ec9d6))


## v0.249.0 (2026-09-10)

### Features

- **coding-datagen**: Wire open datasets with rotating held-out sets
  ([#1709](https://github.com/ditto-assistant/ditto-subnet/pull/1709),
  [`064e8db`](https://github.com/ditto-assistant/ditto-subnet/commit/064e8db073159e259d9bf890b45216985806ae91))

- **platform**: Grade router submissions in shadow mode without ranking them
  ([#1707](https://github.com/ditto-assistant/ditto-subnet/pull/1707),
  [`8683b32`](https://github.com/ditto-assistant/ditto-subnet/commit/8683b322342efe0be0c4efa5545eb1b851da093f))

- **screening-protocol**: Screen shadow routers for held-out generalization
  ([#1708](https://github.com/ditto-assistant/ditto-subnet/pull/1708),
  [`18ed41d`](https://github.com/ditto-assistant/ditto-subnet/commit/18ed41d43597b716d5db6fb38f678d794e3d3f05))

- **validator**: Shadow router track for SN118 DittoBench (model-unlocked, big-four harnesses)
  ([#1730](https://github.com/ditto-assistant/ditto-subnet/pull/1730),
  [`4e38897`](https://github.com/ditto-assistant/ditto-subnet/commit/4e3889738a6888ccf4ed2d93012068350791b12b))


## v0.248.0 (2026-09-10)

### Bug Fixes

- **infra**: Preserve postgres password on day-two converge
  ([#1769](https://github.com/ditto-assistant/ditto-subnet/pull/1769),
  [`54802c2`](https://github.com/ditto-assistant/ditto-subnet/commit/54802c247926ddb1440917a92632a5deac67708e))

### Features

- **infra**: Narrow coding postgres guest admission
  ([#1770](https://github.com/ditto-assistant/ditto-subnet/pull/1770),
  [`5389587`](https://github.com/ditto-assistant/ditto-subnet/commit/538958712f0d2cb3d5d3290d6c3910b2bd2cd7e1))

- **router**: Add shadow-only router starter kit and CI
  ([#1705](https://github.com/ditto-assistant/ditto-subnet/pull/1705),
  [`df9b6f4`](https://github.com/ditto-assistant/ditto-subnet/commit/df9b6f43c7294b7ce08908cb7d692db99eabef48))


## v0.247.0 (2026-09-10)

### Bug Fixes

- **infra**: Default the Hetzner screener fleet to Ditto Inference
  ([#1764](https://github.com/ditto-assistant/ditto-subnet/pull/1764),
  [`a58d044`](https://github.com/ditto-assistant/ditto-subnet/commit/a58d044b5b90c6fac9b6238e51f7c514423510d4))

### Features

- **dashboard**: Apply the Ditto brand kit and typography kit
  ([#1765](https://github.com/ditto-assistant/ditto-subnet/pull/1765),
  [`0a70c31`](https://github.com/ditto-assistant/ditto-subnet/commit/0a70c314f38ce2c198ebc5bfa547f60772700b84))


## v0.246.1 (2026-09-09)

### Bug Fixes

- **pylon**: Align weight reveals with stateful chain epochs
  ([#1756](https://github.com/ditto-assistant/ditto-subnet/pull/1756),
  [`35c7148`](https://github.com/ditto-assistant/ditto-subnet/commit/35c714866e479c095186178fc95d70af4f8e556e))


## v0.246.0 (2026-09-09)

### Bug Fixes

- **infra**: Allow Terraform to manage screener IAP policy
  ([#1762](https://github.com/ditto-assistant/ditto-subnet/pull/1762),
  [`074e8bf`](https://github.com/ditto-assistant/ditto-subnet/commit/074e8bfe90509e185ea98c5b8ba9daa7eaa1af79))

- **platform**: Show final policy rejection evidence only
  ([#1763](https://github.com/ditto-assistant/ditto-subnet/pull/1763),
  [`3622c66`](https://github.com/ditto-assistant/ditto-subnet/commit/3622c66d1d96cee573f98c0c4ec73585cb2b1968))

### Features

- **infra**: Grant the fleet x509 identity access to the Ditto review key
  ([#1719](https://github.com/ditto-assistant/ditto-subnet/pull/1719),
  [`4f12ba9`](https://github.com/ditto-assistant/ditto-subnet/commit/4f12ba9a49c1f84770d358bacc88c7a15225aed1))

- **screener**: Route private review through Ditto Inference
  ([#1693](https://github.com/ditto-assistant/ditto-subnet/pull/1693),
  [`3ece11a`](https://github.com/ditto-assistant/ditto-subnet/commit/3ece11a70274da9971caa70e9b3b94beb07b49df))


## v0.245.0 (2026-09-09)

### Bug Fixes

- **ansible**: Install team SSH keys, so host access survives the bootstrap
  ([#1759](https://github.com/ditto-assistant/ditto-subnet/pull/1759),
  [`4bd61bc`](https://github.com/ditto-assistant/ditto-subnet/commit/4bd61bc76acca36a789ff9d87949e85e8279f90a))

- **infra**: Adopt existing coding evidence secrets
  ([#1751](https://github.com/ditto-assistant/ditto-subnet/pull/1751),
  [`5c8b8fe`](https://github.com/ditto-assistant/ditto-subnet/commit/5c8b8fe05ffcc6182caebaf1111528fbae054858))

- **infra**: Bind coding IAP access to destination IP
  ([#1753](https://github.com/ditto-assistant/ditto-subnet/pull/1753),
  [`6c7e4b7`](https://github.com/ditto-assistant/ditto-subnet/commit/6c7e4b73ffb25ce8f933a634abca8441ade7be96))

- **infra**: Include sysctl in native daemon path
  ([#1758](https://github.com/ditto-assistant/ditto-subnet/pull/1758),
  [`080cb4f`](https://github.com/ditto-assistant/ditto-subnet/commit/080cb4fd2783efc78b4bdddf1e9907888cd0783a))

- **infra**: Let screeners pull signed releases
  ([#1754](https://github.com/ditto-assistant/ditto-subnet/pull/1754),
  [`a41205a`](https://github.com/ditto-assistant/ditto-subnet/commit/a41205a206f6c6f644764dda8a3584d9317a7e50))

- **infra**: Pin approved native Docker candidates
  ([#1755](https://github.com/ditto-assistant/ditto-subnet/pull/1755),
  [`dd369df`](https://github.com/ditto-assistant/ditto-subnet/commit/dd369dfa02ebaf40302d2719009092b4699ce2b2))

- **infra**: Recover pinned native Docker packages
  ([#1757](https://github.com/ditto-assistant/ditto-subnet/pull/1757),
  [`384c05e`](https://github.com/ditto-assistant/ditto-subnet/commit/384c05eed96eec354c89bd49d71bcac740c8ed49))

- **infra**: Settle runtime-owned scaling drift
  ([#1752](https://github.com/ditto-assistant/ditto-subnet/pull/1752),
  [`3b1316e`](https://github.com/ditto-assistant/ditto-subnet/commit/3b1316e37b32869cf03b533d25494fc1ae66a000))

### Chores

- **infra**: Propose native coding host with named custodian
  ([#1750](https://github.com/ditto-assistant/ditto-subnet/pull/1750),
  [`934271d`](https://github.com/ditto-assistant/ditto-subnet/commit/934271d142480cbd733b8d7dfe497db2c39ee742))

### Features

- **infra**: Admit native coding host to postgres
  ([#1760](https://github.com/ditto-assistant/ditto-subnet/pull/1760),
  [`8e0ed20`](https://github.com/ditto-assistant/ditto-subnet/commit/8e0ed20002b3defebc639518f4fc241743cfcb80))


## v0.244.0 (2026-09-09)

### Bug Fixes

- **infra**: Recover PostgreSQL root disk capacity
  ([#1744](https://github.com/ditto-assistant/ditto-subnet/pull/1744),
  [`2a6c1ec`](https://github.com/ditto-assistant/ditto-subnet/commit/2a6c1eca485fc57c9a95ab8dee843e069fd81fda))

### Chores

- **ops**: Add bounded PostgreSQL recovery diagnostics
  ([#1743](https://github.com/ditto-assistant/ditto-subnet/pull/1743),
  [`f993364`](https://github.com/ditto-assistant/ditto-subnet/commit/f993364ac1407a6e3a941025091004a605e5ab4c))

- **tests**: Qualify coding evidence process-death recovery
  ([#1736](https://github.com/ditto-assistant/ditto-subnet/pull/1736),
  [`d4342a4`](https://github.com/ditto-assistant/ditto-subnet/commit/d4342a411e19cdaaaf033a5622ff17ad1704324a))

### Features

- **backroom**: Expose native coding release registration state
  ([#1735](https://github.com/ditto-assistant/ditto-subnet/pull/1735),
  [`640ced7`](https://github.com/ditto-assistant/ditto-subnet/commit/640ced79b9236f70cad927824cc7aefc7dbd8d37))

- **coding**: Bind native controls to approved manifests
  ([#1737](https://github.com/ditto-assistant/ditto-subnet/pull/1737),
  [`fb05812`](https://github.com/ditto-assistant/ditto-subnet/commit/fb058120f0588107d42bcaddddd5d3e8563f221f))

- **coding**: Bind native host preflight to release approvals
  ([#1733](https://github.com/ditto-assistant/ditto-subnet/pull/1733),
  [`d38b30d`](https://github.com/ditto-assistant/ditto-subnet/commit/d38b30d1f7b949d43d6b755e11e81882b21da7a1))

- **coding**: Bound approved single-host shadow rollouts
  ([#1742](https://github.com/ditto-assistant/ditto-subnet/pull/1742),
  [`2d57354`](https://github.com/ditto-assistant/ditto-subnet/commit/2d57354bb4c395ccd16478c07891b09e82f1d628))

- **coding**: Package four-language native release artifacts
  ([#1732](https://github.com/ditto-assistant/ditto-subnet/pull/1732),
  [`21d22a6`](https://github.com/ditto-assistant/ditto-subnet/commit/21d22a6022284050d1df27db32d9a01568e9b107))

- **coding**: Verify native canary evidence without replay
  ([#1739](https://github.com/ditto-assistant/ditto-subnet/pull/1739),
  [`fd902cc`](https://github.com/ditto-assistant/ditto-subnet/commit/fd902cc08cc50cd820355e49154ab9efb3122d6f))


## v0.243.2 (2026-09-08)

### Bug Fixes

- **release**: Use a valid scorer attestation predicate URI
  ([#1740](https://github.com/ditto-assistant/ditto-subnet/pull/1740),
  [`e85f51e`](https://github.com/ditto-assistant/ditto-subnet/commit/e85f51e68a27689f1d144a2715d5936dbdde56ba))


## v0.243.1 (2026-09-08)

### Bug Fixes

- **scoring**: Reject runs with platform inference errors
  ([#1738](https://github.com/ditto-assistant/ditto-subnet/pull/1738),
  [`421ca8e`](https://github.com/ditto-assistant/ditto-subnet/commit/421ca8e11b7f7190fecff458ed395341fb11347f))


## v0.243.0 (2026-09-08)

### Features

- **coding**: Add bounded Rust data transport
  ([#1724](https://github.com/ditto-assistant/ditto-subnet/pull/1724),
  [`8e3e77a`](https://github.com/ditto-assistant/ditto-subnet/commit/8e3e77a33d68aa38aa1d727f0fd6362ac1eb65ef))

- **coding**: Add fixed Rust API bridge and compiled probes
  ([#1725](https://github.com/ditto-assistant/ditto-subnet/pull/1725),
  [`1d2cd5d`](https://github.com/ditto-assistant/ditto-subnet/commit/1d2cd5d512d1467cbcbdce43662f66c70d35990d))

- **coding**: Add four-language runtime qualification controls
  ([#1731](https://github.com/ditto-assistant/ditto-subnet/pull/1731),
  [`162ec42`](https://github.com/ditto-assistant/ditto-subnet/commit/162ec423cd28c8865c2da4d37afdfc86d8dc7f87))

- **coding**: Integrate Rust supervisor and private evidence
  ([#1729](https://github.com/ditto-assistant/ditto-subnet/pull/1729),
  [`92a88a5`](https://github.com/ditto-assistant/ditto-subnet/commit/92a88a5c23e4ab867ace72aaae87cace9b267e4e))

- **coding**: Own Rust compiler and candidate lifecycles
  ([#1728](https://github.com/ditto-assistant/ditto-subnet/pull/1728),
  [`f38970e`](https://github.com/ditto-assistant/ditto-subnet/commit/f38970e8b5cb639d288abc105c8cfa44fae88454))

- **coding**: Verify frozen Rust compiler inputs
  ([#1727](https://github.com/ditto-assistant/ditto-subnet/pull/1727),
  [`176d906`](https://github.com/ditto-assistant/ditto-subnet/commit/176d90608f39f887c42c59cd0f44ffe8fd7dbb0d))


## v0.242.0 (2026-09-08)

### Features

- **coding**: Add closed Rust private suite admission
  ([#1716](https://github.com/ditto-assistant/ditto-subnet/pull/1716),
  [`c596760`](https://github.com/ditto-assistant/ditto-subnet/commit/c5967604a01555e1fc00c953b5471d8096fc7110))

- **coding**: Add parent-owned typed Rust evaluation
  ([#1722](https://github.com/ditto-assistant/ditto-subnet/pull/1722),
  [`29d7dbf`](https://github.com/ditto-assistant/ditto-subnet/commit/29d7dbffd1ddc4c70209c03c98afaaaa336f5200))


## v0.241.0 (2026-09-08)

### Features

- **infra**: Add the screener-review-ditto-inference-key secret and grant
  ([#1717](https://github.com/ditto-assistant/ditto-subnet/pull/1717),
  [`f55e0c8`](https://github.com/ditto-assistant/ditto-subnet/commit/f55e0c8f1ed8efc77b0dd2415f2f3ab46df15d47))


## v0.240.1 (2026-09-08)

### Bug Fixes

- **screener**: Hold a refused adjudication instead of clearing it
  ([#1714](https://github.com/ditto-assistant/ditto-subnet/pull/1714),
  [`0a9756f`](https://github.com/ditto-assistant/ditto-subnet/commit/0a9756f065468847280e6335d3ba06aca70b8c93))


## v0.240.0 (2026-09-08)

### Features

- **coding**: Support private Node suite promises and callbacks
  ([#1715](https://github.com/ditto-assistant/ditto-subnet/pull/1715),
  [`c7ef93d`](https://github.com/ditto-assistant/ditto-subnet/commit/c7ef93d9450309b3f3a6a434fba0fadff39e6415))


## v0.239.0 (2026-09-07)

### Features

- **coding**: Extend Python oracle suite compatibility
  ([#1712](https://github.com/ditto-assistant/ditto-subnet/pull/1712),
  [`442ad46`](https://github.com/ditto-assistant/ditto-subnet/commit/442ad4691dcee1b40f1934db3f29df3caaca1504))


## v0.238.0 (2026-09-07)

### Features

- **coding**: Add confined Go grading runtime
  ([#1710](https://github.com/ditto-assistant/ditto-subnet/pull/1710),
  [`183d026`](https://github.com/ditto-assistant/ditto-subnet/commit/183d0269287cc44328681bce3931ba036d9733f3))

- **coding**: Confine compiled candidates before initialization
  ([#1704](https://github.com/ditto-assistant/ditto-subnet/pull/1704),
  [`df34679`](https://github.com/ditto-assistant/ditto-subnet/commit/df346793fb16f7a675fff761fc4ba65158f41837))


## v0.237.0 (2026-09-07)

### Features

- Package and verify the installed native coding runtime
  ([#1701](https://github.com/ditto-assistant/ditto-subnet/pull/1701),
  [`f7cdd75`](https://github.com/ditto-assistant/ditto-subnet/commit/f7cdd756cd1fffe2532cef8ff98ba1d5788fe12a))

- Recover reserved native coding evidence without replay
  ([#1698](https://github.com/ditto-assistant/ditto-subnet/pull/1698),
  [`1e107ad`](https://github.com/ditto-assistant/ditto-subnet/commit/1e107ad823b46bf57f4e6f0ff95b678098c6e94e))

- **coding**: Add grant-bound native key custody service
  ([#1697](https://github.com/ditto-assistant/ditto-subnet/pull/1697),
  [`253f172`](https://github.com/ditto-assistant/ditto-subnet/commit/253f172d4d00d2b7c6ea3f196e1188d10622f268))

- **coding**: Add trusted Node TypeScript assertion driver
  ([#1703](https://github.com/ditto-assistant/ditto-subnet/pull/1703),
  [`6780336`](https://github.com/ditto-assistant/ditto-subnet/commit/67803361db16b472c8e62a90f8f846cd86b85ad4))

- **coding**: Import approved native executor OCI images
  ([#1702](https://github.com/ditto-assistant/ditto-subnet/pull/1702),
  [`5195b03`](https://github.com/ditto-assistant/ditto-subnet/commit/5195b034e5eb1b85b092725c3052465745ad5be5))

- **coding**: Wire protected platform control signer startup
  ([#1696](https://github.com/ditto-assistant/ditto-subnet/pull/1696),
  [`8e853d1`](https://github.com/ditto-assistant/ditto-subnet/commit/8e853d17c7cd11fc1b24fd3594bf8a38ab561f72))

- **infra**: Add default-off native coding daemon role
  ([#1695](https://github.com/ditto-assistant/ditto-subnet/pull/1695),
  [`95db09f`](https://github.com/ditto-assistant/ditto-subnet/commit/95db09f8eee5e4358d2e7168e46dcf64b3fb5d36))

- **infra**: Add dormant platform coding v2 host foundation
  ([#1694](https://github.com/ditto-assistant/ditto-subnet/pull/1694),
  [`4e9bf3b`](https://github.com/ditto-assistant/ditto-subnet/commit/4e9bf3b16b65dca30f14b441fc83c8847d92b1de))

- **infra**: Add the native private PostgreSQL path
  ([#1700](https://github.com/ditto-assistant/ditto-subnet/pull/1700),
  [`bead870`](https://github.com/ditto-assistant/ditto-subnet/commit/bead870ac896cd119b67a30a5a0ab048747908d9))

- **infra**: Scope native worker connectivity by cgroup
  ([#1699](https://github.com/ditto-assistant/ditto-subnet/pull/1699),
  [`fd7c3fa`](https://github.com/ditto-assistant/ditto-subnet/commit/fd7c3fa35918a35c51c05c98f23d01b3a635dac0))


## v0.236.0 (2026-09-07)

### Features

- **screener**: Announce fleet release and builtin policy in heartbeats
  ([#1684](https://github.com/ditto-assistant/ditto-subnet/pull/1684),
  [`decad9f`](https://github.com/ditto-assistant/ditto-subnet/commit/decad9f5d309b3af81aaeb7d66dcac719abf4aac))


## v0.235.0 (2026-09-07)

### Features

- **coding**: Add restricted python oracle driver image
  ([#1692](https://github.com/ditto-assistant/ditto-subnet/pull/1692),
  [`e82b47a`](https://github.com/ditto-assistant/ditto-subnet/commit/e82b47aba060a8241c2449b31edc1ea706a4cac9))


## v0.234.1 (2026-09-06)

### Bug Fixes

- **platform**: Consolidate dashboard canonical origins
  ([#1691](https://github.com/ditto-assistant/ditto-subnet/pull/1691),
  [`331fcc9`](https://github.com/ditto-assistant/ditto-subnet/commit/331fcc90094762abb8162284fea23a29635f78ec))


## v0.234.0 (2026-09-06)

### Documentation

- Propose Router & Compression competition v1 (shadow contract)
  ([#1683](https://github.com/ditto-assistant/ditto-subnet/pull/1683),
  [`b93ed2f`](https://github.com/ditto-assistant/ditto-subnet/commit/b93ed2f2dbaf2217342132e16f501bfab136d40e))

### Features

- **coding**: Compose private platform worker startup
  ([#1690](https://github.com/ditto-assistant/ditto-subnet/pull/1690),
  [`c3cea91`](https://github.com/ditto-assistant/ditto-subnet/commit/c3cea913874bb6983bc5d63ebf3671bd7f165c2a))


## v0.233.0 (2026-09-06)

### Features

- **coding**: Add protected one-attempt hosted worker launcher
  ([#1689](https://github.com/ditto-assistant/ditto-subnet/pull/1689),
  [`c45987e`](https://github.com/ditto-assistant/ditto-subnet/commit/c45987ec24a87331809a732bddfe454ab56b339f))


## v0.232.0 (2026-09-06)

### Features

- **coding**: Connect native grading and signed terminal results
  ([#1688](https://github.com/ditto-assistant/ditto-subnet/pull/1688),
  [`3fab9b5`](https://github.com/ditto-assistant/ditto-subnet/commit/3fab9b5ccbf2b6d16ad04d88ac217279c3e96daf))


## v0.231.0 (2026-09-06)

### Features

- **coding**: Connect platform authoring control adapters
  ([#1662](https://github.com/ditto-assistant/ditto-subnet/pull/1662),
  [`eec5bb3`](https://github.com/ditto-assistant/ditto-subnet/commit/eec5bb3c787158828951cc0c580a09c0b4f686a3))


## v0.230.0 (2026-09-06)

### Features

- **screener**: Screening policy v12 names scorer-visible slot rewrites
  ([#1660](https://github.com/ditto-assistant/ditto-subnet/pull/1660),
  [`a18cd02`](https://github.com/ditto-assistant/ditto-subnet/commit/a18cd02af5764caf3edfdd0e1aacd6c71ffaabff))


## v0.229.0 (2026-09-06)

### Features

- **coding**: Coordinate native authoring worker lifecycle
  ([#1659](https://github.com/ditto-assistant/ditto-subnet/pull/1659),
  [`e4ec5c7`](https://github.com/ditto-assistant/ditto-subnet/commit/e4ec5c7690745a6f63cece246bf867e679d2ca81))


## v0.228.0 (2026-09-06)

### Features

- **coding**: Seal native inference evidence in Hippius
  ([#1658](https://github.com/ditto-assistant/ditto-subnet/pull/1658),
  [`bd1f915`](https://github.com/ditto-assistant/ditto-subnet/commit/bd1f915ef4be03c797f9e2d5f9a7a2a753708669))


## v0.227.0 (2026-09-06)

### Features

- **coding**: Bind runtime budget and provider profiles
  ([#1657](https://github.com/ditto-assistant/ditto-subnet/pull/1657),
  [`3b51429`](https://github.com/ditto-assistant/ditto-subnet/commit/3b514296edeabfcd6034cbf325d664ef7ff6f796))


## v0.226.0 (2026-09-06)

### Features

- **coding**: Connect native source-bound inference relay
  ([#1656](https://github.com/ditto-assistant/ditto-subnet/pull/1656),
  [`13c1a47`](https://github.com/ditto-assistant/ditto-subnet/commit/13c1a4797a0409cac53d763e8fb3cc9193876a39))


## v0.225.0 (2026-09-06)

### Features

- **coding**: Add native hosted provider adapter
  ([#1655](https://github.com/ditto-assistant/ditto-subnet/pull/1655),
  [`c6aa33a`](https://github.com/ditto-assistant/ditto-subnet/commit/c6aa33a1b10ceaf5c9bba865c5d4bc147b12270d))


## v0.224.0 (2026-09-06)

### Features

- **coding**: Add native hosted inference authority and budgets
  ([#1654](https://github.com/ditto-assistant/ditto-subnet/pull/1654),
  [`fe4457b`](https://github.com/ditto-assistant/ditto-subnet/commit/fe4457b3dcc9202718c4af9768712524bf65263b))


## v0.223.0 (2026-09-06)

### Features

- **coding**: Assemble verified hosted authoring inputs
  ([#1653](https://github.com/ditto-assistant/ditto-subnet/pull/1653),
  [`86e0a57`](https://github.com/ditto-assistant/ditto-subnet/commit/86e0a5789fc2019a3b756cb5dec16b11b20c7cd2))


## v0.222.0 (2026-09-06)

### Features

- **coding**: Connect hosted lifecycle to PostgreSQL start authority
  ([#1652](https://github.com/ditto-assistant/ditto-subnet/pull/1652),
  [`473fdcd`](https://github.com/ditto-assistant/ditto-subnet/commit/473fdcd0f320b47ed6d38e8c3cc45060bd483e0b))


## v0.221.0 (2026-09-06)

### Features

- **coding**: Add native hosted harness lifecycle and source routes
  ([#1651](https://github.com/ditto-assistant/ditto-subnet/pull/1651),
  [`ce6d14d`](https://github.com/ditto-assistant/ditto-subnet/commit/ce6d14d4a41c3e667950fa1f3f0048bca0b59faf))


## v0.220.0 (2026-09-06)

### Features

- **coding**: Connect native v2 harness requests and starter
  ([#1650](https://github.com/ditto-assistant/ditto-subnet/pull/1650),
  [`c12fcf0`](https://github.com/ditto-assistant/ditto-subnet/commit/c12fcf00124d6561b8967eddb155ab20a495d8b5))


## v0.219.0 (2026-09-05)

### Features

- **coding**: Add native hosted grading and pinned execution
  ([#1649](https://github.com/ditto-assistant/ditto-subnet/pull/1649),
  [`5953d8b`](https://github.com/ditto-assistant/ditto-subnet/commit/5953d8b4b8c313606f897de3d5949f93961f0ca2))


## v0.218.0 (2026-09-05)

### Features

- **coding**: Add native hosted authoring and snapshot replay
  ([#1648](https://github.com/ditto-assistant/ditto-subnet/pull/1648),
  [`11d419c`](https://github.com/ditto-assistant/ditto-subnet/commit/11d419cddf3d1019234cbeae64f5156a17763a2f))

- **coding**: Persist hosted private grants and patch freeze
  ([#1646](https://github.com/ditto-assistant/ditto-subnet/pull/1646),
  [`afc8dd9`](https://github.com/ditto-assistant/ditto-subnet/commit/afc8dd9b17e3559ee84af2e1b00e6814364a46f0))


## v0.217.0 (2026-09-05)

### Features

- **coding**: Add default-off hosted control admission API
  ([#1645](https://github.com/ditto-assistant/ditto-subnet/pull/1645),
  [`9f6b82a`](https://github.com/ditto-assistant/ditto-subnet/commit/9f6b82a6a6a24199033d51f85e9d5d09b8c17c1f))


## v0.216.1 (2026-09-05)

### Bug Fixes

- **coding**: Validate private snapshot capsules before use
  ([#1644](https://github.com/ditto-assistant/ditto-subnet/pull/1644),
  [`463ab9b`](https://github.com/ditto-assistant/ditto-subnet/commit/463ab9b545de2cc92bbdbb1a1eb806bcbea4332c))


## v0.216.0 (2026-09-05)

### Features

- **coding**: Persist hosted admission and one-way attempt starts
  ([#1643](https://github.com/ditto-assistant/ditto-subnet/pull/1643),
  [`7e47ab6`](https://github.com/ditto-assistant/ditto-subnet/commit/7e47ab69a7cce7faac40cdbf6108d0f7bd213c08))


## v0.215.0 (2026-09-05)

### Bug Fixes

- **coding**: Bind private v2 issues and payloads to catalog leaves
  ([#1634](https://github.com/ditto-assistant/ditto-subnet/pull/1634),
  [`435c7d2`](https://github.com/ditto-assistant/ditto-subnet/commit/435c7d27b276505d4060abfe001c7c0086c0ad1c))

### Features

- **coding**: Retrieve private v2 inputs through scoped grants
  ([#1641](https://github.com/ditto-assistant/ditto-subnet/pull/1641),
  [`ba9ee9d`](https://github.com/ditto-assistant/ditto-subnet/commit/ba9ee9dd9049ebadac9e2085bc683b5849062fe3))


## v0.214.0 (2026-09-05)

### Features

- **coding**: Bound hosted validator control transport
  ([#1642](https://github.com/ditto-assistant/ditto-subnet/pull/1642),
  [`a7c64a3`](https://github.com/ditto-assistant/ditto-subnet/commit/a7c64a3450af7d76c791ee3935b75f9b189233b4))


## v0.213.2 (2026-09-05)

### Bug Fixes

- **coding**: Bound identifiers without rejecting source text
  ([#1638](https://github.com/ditto-assistant/ditto-subnet/pull/1638),
  [`1ef5530`](https://github.com/ditto-assistant/ditto-subnet/commit/1ef5530ccd55fc0c700bec26b573f4e25f1f52fd))

- **coding**: Reject leftover private v2 objects and bind AAD
  ([#1637](https://github.com/ditto-assistant/ditto-subnet/pull/1637),
  [`b53e9ea`](https://github.com/ditto-assistant/ditto-subnet/commit/b53e9ea2d7ef8d0a9b55a268b0e408dff18fdcb6))


## v0.213.1 (2026-09-05)

### Bug Fixes

- **coding**: Verify private v2 publication receipts on load
  ([#1636](https://github.com/ditto-assistant/ditto-subnet/pull/1636),
  [`c7d119d`](https://github.com/ditto-assistant/ditto-subnet/commit/c7d119d683e1b930b0f8359ebb277995cd46a61a))


## v0.213.0 (2026-09-05)

### Features

- **coding**: Verify hosted request and result projections
  ([#1640](https://github.com/ditto-assistant/ditto-subnet/pull/1640),
  [`76d5a84`](https://github.com/ditto-assistant/ditto-subnet/commit/76d5a8429c217b32766a5129edd2cd81d5fec238))


## v0.212.0 (2026-09-05)

### Features

- **coding**: Ship ten public practice tasks in the repository
  ([#1635](https://github.com/ditto-assistant/ditto-subnet/pull/1635),
  [`f19415c`](https://github.com/ditto-assistant/ditto-subnet/commit/f19415c009a965e63b703303b5b0e95a8fbddb64))


## v0.211.0 (2026-09-05)

### Documentation

- **coding**: Define Platform-hosted private execution
  ([#1633](https://github.com/ditto-assistant/ditto-subnet/pull/1633),
  [`5d460b9`](https://github.com/ditto-assistant/ditto-subnet/commit/5d460b9c8cdb43f8a5c6d0c7d8d224271bf0bd48))

### Features

- **coding**: Register private v2 releases
  ([#1632](https://github.com/ditto-assistant/ditto-subnet/pull/1632),
  [`3cf01c6`](https://github.com/ditto-assistant/ditto-subnet/commit/3cf01c6c0ff81055bd708a031cd95d58e0183192))


## v0.210.0 (2026-09-05)

### Bug Fixes

- **preview**: Allow slow cold-stack bootstraps
  ([#1631](https://github.com/ditto-assistant/ditto-subnet/pull/1631),
  [`aadebbd`](https://github.com/ditto-assistant/ditto-subnet/commit/aadebbdf12fff455c06e2e3c3307d1aca109711d))

- **preview**: Complete isolated stack bootstrap
  ([#1620](https://github.com/ditto-assistant/ditto-subnet/pull/1620),
  [`5d73544`](https://github.com/ditto-assistant/ditto-subnet/commit/5d735445c64bd4dc021c25a1dc1cc3b6a3e3c666))

- **preview**: Copy snapshot archives without stdout framing
  ([#1621](https://github.com/ditto-assistant/ditto-subnet/pull/1621),
  [`faedbb7`](https://github.com/ditto-assistant/ditto-subnet/commit/faedbb783058323436ea1fc9fd3cb9720d90e224))

- **preview**: Exclude sensitive rows during restore
  ([#1626](https://github.com/ditto-assistant/ditto-subnet/pull/1626),
  [`4774046`](https://github.com/ditto-assistant/ditto-subnet/commit/4774046f6b6924f40ccabc15613602a9ba68ac64))

- **preview**: Match production postgres archive version
  ([#1623](https://github.com/ditto-assistant/ditto-subnet/pull/1623),
  [`76a2423`](https://github.com/ditto-assistant/ditto-subnet/commit/76a242348ac98ea80e7e35c0d473247e6e26272c))

- **preview**: Publish schema-only stack copies
  ([#1627](https://github.com/ditto-assistant/ditto-subnet/pull/1627),
  [`5863c8b`](https://github.com/ditto-assistant/ditto-subnet/commit/5863c8b1d56acc7f6a9b9d22b4e7805829d75ff3))

- **preview**: Resolve production extension schema
  ([#1628](https://github.com/ditto-assistant/ditto-subnet/pull/1628),
  [`ee03d4f`](https://github.com/ditto-assistant/ditto-subnet/commit/ee03d4fd678fa6f701e3653d6f59f1ae2969070a))

- **preview**: Restore snapshots with pgvector
  ([#1625](https://github.com/ditto-assistant/ditto-subnet/pull/1625),
  [`3a1a02f`](https://github.com/ditto-assistant/ditto-subnet/commit/3a1a02f37669c511b3f85990768b0b7d8b8d2612))

- **preview**: Specify snapshot signing region
  ([#1630](https://github.com/ditto-assistant/ditto-subnet/pull/1630),
  [`fd6fac9`](https://github.com/ditto-assistant/ditto-subnet/commit/fd6fac9320fc0fe0672854b6452fd5d6056e3b3e))

- **preview**: Wait for durable sanitizer database
  ([#1622](https://github.com/ditto-assistant/ditto-subnet/pull/1622),
  [`47104a7`](https://github.com/ditto-assistant/ditto-subnet/commit/47104a710e96e731c7ba4a3e2b89d59881e0c071))

### Features

- **coding**: Publish private v2 payload to Hippius
  ([#1624](https://github.com/ditto-assistant/ditto-subnet/pull/1624),
  [`a7aa077`](https://github.com/ditto-assistant/ditto-subnet/commit/a7aa077e286de0e31029042a20d16f4f54c0457f))


## v0.209.0 (2026-09-04)

### Bug Fixes

- **coding**: Reject format-control characters in identifiers
  ([#1608](https://github.com/ditto-assistant/ditto-subnet/pull/1608),
  [`bdfce36`](https://github.com/ditto-assistant/ditto-subnet/commit/bdfce36dbdfc1c31b559d679a1972b34f7a74c22))

- **coding-contract**: Freeze v2 vectors and reject private grouping
  ([#1609](https://github.com/ditto-assistant/ditto-subnet/pull/1609),
  [`bf597c8`](https://github.com/ditto-assistant/ditto-subnet/commit/bf597c8ea84b11b6db5fc00b36e4d4644bf67504))

- **coding-practice**: Accept OpaqueId-length case and profile IDs
  ([#1606](https://github.com/ditto-assistant/ditto-subnet/pull/1606),
  [`9adf9b9`](https://github.com/ditto-assistant/ditto-subnet/commit/9adf9b96f57be4d2834d764b47c37a9e329019da))

- **coding-worker**: Include exception text in attempt failure logs
  ([#1607](https://github.com/ditto-assistant/ditto-subnet/pull/1607),
  [`dac121c`](https://github.com/ditto-assistant/ditto-subnet/commit/dac121c16f71b9254be824dd7d916977dd74ce0b))

- **infra**: Bootstrap preview state lock
  ([#1618](https://github.com/ditto-assistant/ditto-subnet/pull/1618),
  [`9b1ef47`](https://github.com/ditto-assistant/ditto-subnet/commit/9b1ef47e56db1cd92a87f72b252c9e0d582be9b0))

- **infra**: Bootstrap preview state object
  ([#1619](https://github.com/ditto-assistant/ditto-subnet/pull/1619),
  [`a6352d2`](https://github.com/ditto-assistant/ditto-subnet/commit/a6352d207573604fd39cbc236586d41c557e1fb3))

### Chores

- **coding-starter**: Drop unused uuid and document dotenv split
  ([#1605](https://github.com/ditto-assistant/ditto-subnet/pull/1605),
  [`5083503`](https://github.com/ditto-assistant/ditto-subnet/commit/5083503e5db9f3a70925d7877c0bc3ea77163bc4))

### Features

- **coding**: Package private v2 payload
  ([#1615](https://github.com/ditto-assistant/ditto-subnet/pull/1615),
  [`c4d946f`](https://github.com/ditto-assistant/ditto-subnet/commit/c4d946f9210c52096b283460920dec5abb8d25b2))

- **coding**: Prepare private v2 transport and canary plan
  ([#1616](https://github.com/ditto-assistant/ditto-subnet/pull/1616),
  [`ee28da1`](https://github.com/ditto-assistant/ditto-subnet/commit/ee28da19a89920247407e21a9fbdc997c4ba4b6a))

- **coding-datagen**: Compile private v2 catalog
  ([#1614](https://github.com/ditto-assistant/ditto-subnet/pull/1614),
  [`14805a3`](https://github.com/ditto-assistant/ditto-subnet/commit/14805a3f80f6577ece37279c8d84f0bea7046cb1))


## v0.208.0 (2026-09-04)

### Features

- **preview**: Deploy bounded stack previews
  ([#1263](https://github.com/ditto-assistant/ditto-subnet/pull/1263),
  [`14f93fc`](https://github.com/ditto-assistant/ditto-subnet/commit/14f93fc7b8f6f544bae405419c652ad43ae81b71))


## v0.207.1 (2026-09-04)

### Bug Fixes

- **preview**: Publish Cloudflare Pages previews reliably
  ([#1602](https://github.com/ditto-assistant/ditto-subnet/pull/1602),
  [`a362a3d`](https://github.com/ditto-assistant/ditto-subnet/commit/a362a3d155c26b8f8706900f94e138f91ccec374))


## v0.207.0 (2026-09-04)

### Features

- **coding-contract**: Define private catalog v2 task
  ([#1612](https://github.com/ditto-assistant/ditto-subnet/pull/1612),
  [`3aee27a`](https://github.com/ditto-assistant/ditto-subnet/commit/3aee27a8c46c1f1beb15f42a64b7d520bd15d3f2))


## v0.206.0 (2026-09-04)

### Features

- **coding-datagen**: Require semantic group review
  ([#1611](https://github.com/ditto-assistant/ditto-subnet/pull/1611),
  [`36b8df8`](https://github.com/ditto-assistant/ditto-subnet/commit/36b8df8731fcc12dfb8711f2156c66df5a25708b))


## v0.205.1 (2026-09-04)

### Bug Fixes

- **coding-datagen**: Allow task-bound runner profiles
  ([#1604](https://github.com/ditto-assistant/ditto-subnet/pull/1604),
  [`90e31fa`](https://github.com/ditto-assistant/ditto-subnet/commit/90e31fa6915d12a86bb90e19659b1b2c41d48269))


## v0.205.0 (2026-09-04)

### Features

- **coding-datagen**: Audit private corpus progress
  ([#1603](https://github.com/ditto-assistant/ditto-subnet/pull/1603),
  [`5e228e6`](https://github.com/ditto-assistant/ditto-subnet/commit/5e228e67f65d2b30af352ade960aa56cf1c43697))


## v0.204.0 (2026-09-04)

### Features

- **coding-datagen**: Require private calibration evidence
  ([#1601](https://github.com/ditto-assistant/ditto-subnet/pull/1601),
  [`1939900`](https://github.com/ditto-assistant/ditto-subnet/commit/1939900240da13992fdb4a7e612151cb78ed0004))


## v0.203.1 (2026-09-04)

### Bug Fixes

- **coding-datagen**: Bind private memory bundles
  ([#1599](https://github.com/ditto-assistant/ditto-subnet/pull/1599),
  [`c538d62`](https://github.com/ditto-assistant/ditto-subnet/commit/c538d62424be0f78345e79db2e002056846fd1c6))

- **infra**: Omit empty Pages compatibility flags
  ([#1600](https://github.com/ditto-assistant/ditto-subnet/pull/1600),
  [`88cbca7`](https://github.com/ditto-assistant/ditto-subnet/commit/88cbca76667097c6d77a6df257fd5470290eaf84))


## v0.203.0 (2026-09-04)

### Features

- **coding-datagen**: Compile private v2 releases
  ([#1598](https://github.com/ditto-assistant/ditto-subnet/pull/1598),
  [`a8a453a`](https://github.com/ditto-assistant/ditto-subnet/commit/a8a453a47ed9929d96aa12391b48ddb28f5b24fa))


## v0.202.0 (2026-09-04)

### Bug Fixes

- **scoring**: Enforce current continual seed cap
  ([#1526](https://github.com/ditto-assistant/ditto-subnet/pull/1526),
  [`295a901`](https://github.com/ditto-assistant/ditto-subnet/commit/295a90154568569538d24251e1faeac55b902282))

### Features

- **coding-datagen**: Add private authoring CLI
  ([#1597](https://github.com/ditto-assistant/ditto-subnet/pull/1597),
  [`3d3c37c`](https://github.com/ditto-assistant/ditto-subnet/commit/3d3c37c5cf808982416fcb065bafcb38444f04fa))


## v0.201.0 (2026-09-04)

### Features

- **coding-datagen**: Plan public v2 publication
  ([#1596](https://github.com/ditto-assistant/ditto-subnet/pull/1596),
  [`1136980`](https://github.com/ditto-assistant/ditto-subnet/commit/113698046d1d84c7afed4385f56c9799384e5c28))


## v0.200.1 (2026-09-04)

### Bug Fixes

- **coding-datagen**: Hide visible bundles and stabilize private groups
  ([#1589](https://github.com/ditto-assistant/ditto-subnet/pull/1589),
  [`8874db3`](https://github.com/ditto-assistant/ditto-subnet/commit/8874db3ee333093642bcd66728ded432c6366f5a))

- **coding-datagen**: Match practice health seed and grade to certifier
  ([#1591](https://github.com/ditto-assistant/ditto-subnet/pull/1591),
  [`0841329`](https://github.com/ditto-assistant/ditto-subnet/commit/084132953b4f8219e948f188b98b67fdd726c49f))

- **coding-starter**: Honor tool budget and wall-time activity
  ([#1592](https://github.com/ditto-assistant/ditto-subnet/pull/1592),
  [`f4ec876`](https://github.com/ditto-assistant/ditto-subnet/commit/f4ec87602053a5f40cdab6c3f61e820afcc84181))

- **platform**: Canonicalize coding memory assignment HMAC
  ([#1590](https://github.com/ditto-assistant/ditto-subnet/pull/1590),
  [`f753aa3`](https://github.com/ditto-assistant/ditto-subnet/commit/f753aa36d82c09f8ef3ca1c3a56ab6a9fdb8ac73))

- **validator**: Bind v2 aggregation identity and pairing
  ([#1588](https://github.com/ditto-assistant/ditto-subnet/pull/1588),
  [`d342320`](https://github.com/ditto-assistant/ditto-subnet/commit/d342320b0e7a0eb223a6199d16a273e5b540b4b2))


## v0.200.0 (2026-09-04)

### Features

- **coding-datagen**: Expose public v2 release CLI
  ([#1595](https://github.com/ditto-assistant/ditto-subnet/pull/1595),
  [`245b30c`](https://github.com/ditto-assistant/ditto-subnet/commit/245b30c4b50c392a1e99c624b85133b59dee8ef5))


## v0.199.1 (2026-09-04)

### Bug Fixes

- **coding-datagen**: Reject patch-form task text
  ([#1594](https://github.com/ditto-assistant/ditto-subnet/pull/1594),
  [`65355ec`](https://github.com/ditto-assistant/ditto-subnet/commit/65355ec9a4e89195c1f490f003c43f6e4b98a709))


## v0.199.0 (2026-09-04)

### Features

- **coding-datagen**: Run public v2 tasks locally
  ([#1587](https://github.com/ditto-assistant/ditto-subnet/pull/1587),
  [`4771266`](https://github.com/ditto-assistant/ditto-subnet/commit/4771266dad3869641650f980d5d26777c67f26ce))


## v0.198.2 (2026-09-04)

### Bug Fixes

- **coding**: Freeze and grade not_invoked empty authoring
  ([#1582](https://github.com/ditto-assistant/ditto-subnet/pull/1582),
  [`79df1b2`](https://github.com/ditto-assistant/ditto-subnet/commit/79df1b27a68a676ee99faa0254db5257a919cfb0))

- **codinghost**: Give canary its own harness instance slot
  ([#1584](https://github.com/ditto-assistant/ditto-subnet/pull/1584),
  [`a0fdbc9`](https://github.com/ditto-assistant/ditto-subnet/commit/a0fdbc9452593f1c2590f90635d931a007684e1f))

- **validator**: Close started coding claims with terminal failure
  ([#1583](https://github.com/ditto-assistant/ditto-subnet/pull/1583),
  [`67a5496`](https://github.com/ditto-assistant/ditto-subnet/commit/67a5496e2ab56bb10a78172c2ab7aef939d0f32f))


## v0.198.1 (2026-09-04)

### Bug Fixes

- **coding-datagen**: Allow offline Cargo lock refresh
  ([#1586](https://github.com/ditto-assistant/ditto-subnet/pull/1586),
  [`c812a08`](https://github.com/ditto-assistant/ditto-subnet/commit/c812a0897c8c1e4ca4cdd90b9b6dd5242fbdbea9))


## v0.198.0 (2026-09-04)

### Bug Fixes

- **coding-datagen**: Bind public snapshot file modes
  ([#1577](https://github.com/ditto-assistant/ditto-subnet/pull/1577),
  [`5fe8a73`](https://github.com/ditto-assistant/ditto-subnet/commit/5fe8a73b3994625b5105d9651ec2062f5ae2e8fd))

### Features

- **coding-datagen**: Archive public snapshots
  ([#1578](https://github.com/ditto-assistant/ditto-subnet/pull/1578),
  [`1f6218f`](https://github.com/ditto-assistant/ditto-subnet/commit/1f6218fb36d9330c1ed11dace7fc1985bbc9a9b5))

- **coding-datagen**: Validate public task controls
  ([#1581](https://github.com/ditto-assistant/ditto-subnet/pull/1581),
  [`ad03b1f`](https://github.com/ditto-assistant/ditto-subnet/commit/ad03b1f3da392834c6f7883df53fd18087331642))


## v0.197.1 (2026-09-04)

### Bug Fixes

- **coding-terminal**: Keep quarantined groups as unsolved zeros
  ([#1574](https://github.com/ditto-assistant/ditto-subnet/pull/1574),
  [`f4d8716`](https://github.com/ditto-assistant/ditto-subnet/commit/f4d87169b6d883e570228250c71b80cb257cf69e))

- **validator**: Pass claim instance into coding grading leases
  ([#1575](https://github.com/ditto-assistant/ditto-subnet/pull/1575),
  [`e0f144d`](https://github.com/ditto-assistant/ditto-subnet/commit/e0f144d90bc279ca0a79153c4f8a75b04ab16571))


## v0.197.0 (2026-09-04)

### Documentation

- **backroom**: Define private shadow operations v2
  ([#1573](https://github.com/ditto-assistant/ditto-subnet/pull/1573),
  [`6ccbbbd`](https://github.com/ditto-assistant/ditto-subnet/commit/6ccbbbdbdbcf239ca72008ffaddef4fb3b9e5dbe))

- **coding**: Define private authoring v2
  ([#1564](https://github.com/ditto-assistant/ditto-subnet/pull/1564),
  [`493ca27`](https://github.com/ditto-assistant/ditto-subnet/commit/493ca27fdb423d957a477a92506c73034ad76ab6))

- **coding**: Define private release package v2
  ([#1567](https://github.com/ditto-assistant/ditto-subnet/pull/1567),
  [`ae309b4`](https://github.com/ditto-assistant/ditto-subnet/commit/ae309b4e9c6100a09d93655bdb3918c3e59d5cf5))

- **coding**: Define private shadow terminal v2
  ([#1572](https://github.com/ditto-assistant/ditto-subnet/pull/1572),
  [`5d6deaf`](https://github.com/ditto-assistant/ditto-subnet/commit/5d6deafa147d900395ccc07079cf5d321dcd90fa))

- **coding**: Define public practice v2
  ([#1554](https://github.com/ditto-assistant/ditto-subnet/pull/1554),
  [`3f74436`](https://github.com/ditto-assistant/ditto-subnet/commit/3f74436e9ab3358ee9b4c9af8b1ce799ae7c87e1))

- **coding**: Define public v2 certification canary
  ([#1562](https://github.com/ditto-assistant/ditto-subnet/pull/1562),
  [`3b9f8ae`](https://github.com/ditto-assistant/ditto-subnet/commit/3b9f8ae6214c4510b6d7a9cc4d2fd5aecdba4e5c))

- **platform**: Define private object leases v2
  ([#1570](https://github.com/ditto-assistant/ditto-subnet/pull/1570),
  [`b3daaad`](https://github.com/ditto-assistant/ditto-subnet/commit/b3daaadd2bdd8917579f5514495de18c413124b5))

- **platform**: Define private release registry v2
  ([#1568](https://github.com/ditto-assistant/ditto-subnet/pull/1568),
  [`1aa39ae`](https://github.com/ditto-assistant/ditto-subnet/commit/1aa39aeb346b4050e0a85e7431504daa88a92962))

- **platform**: Define private selection v2
  ([#1569](https://github.com/ditto-assistant/ditto-subnet/pull/1569),
  [`8c67883`](https://github.com/ditto-assistant/ditto-subnet/commit/8c678834d1e43af16b4e472f95c0445aba7ff6b8))

- **validator**: Define private shadow execution v2
  ([#1571](https://github.com/ditto-assistant/ditto-subnet/pull/1571),
  [`ebb3fe7`](https://github.com/ditto-assistant/ditto-subnet/commit/ebb3fe74b9bfdb7dc13882f1b65ddd2b7f8e47d5))

### Features

- **coding-cli**: Summarize public practice results
  ([#1561](https://github.com/ditto-assistant/ditto-subnet/pull/1561),
  [`c415bb5`](https://github.com/ditto-assistant/ditto-subnet/commit/c415bb5fba6f9b6e4aa310ec96f0fc5d38140b02))

- **coding-contract**: Add local practice result v2
  ([#1555](https://github.com/ditto-assistant/ditto-subnet/pull/1555),
  [`98deaec`](https://github.com/ditto-assistant/ditto-subnet/commit/98deaec935aa9e89a94cd9a680d4eb85f46edc92))

- **coding-datagen**: Add public source intake
  ([#1558](https://github.com/ditto-assistant/ditto-subnet/pull/1558),
  [`8c6e7bb`](https://github.com/ditto-assistant/ditto-subnet/commit/8c6e7bbdc04d153922ab77484e241e1a3ed169fa))

- **coding-datagen**: Add sanitized repository snapshots
  ([#1557](https://github.com/ditto-assistant/ditto-subnet/pull/1557),
  [`9e681e8`](https://github.com/ditto-assistant/ditto-subnet/commit/9e681e840cab5191b6df0c8f43eca96c06972894))

- **coding-datagen**: Audit private task inputs
  ([#1566](https://github.com/ditto-assistant/ditto-subnet/pull/1566),
  [`5d65dcc`](https://github.com/ditto-assistant/ditto-subnet/commit/5d65dcc86f12efe56a62dd8c5290a9fa18a11b22))

- **coding-datagen**: Compile private v2 group manifests
  ([#1565](https://github.com/ditto-assistant/ditto-subnet/pull/1565),
  [`ffdc8e7`](https://github.com/ditto-assistant/ditto-subnet/commit/ffdc8e76d2df4786ab38343568a4a97d50efbf1c))

- **coding-datagen**: Compile public v2 task packs
  ([#1560](https://github.com/ditto-assistant/ditto-subnet/pull/1560),
  [`ea011a4`](https://github.com/ditto-assistant/ditto-subnet/commit/ea011a4a8075e83bda006f8bcc708f46c3369f0e))

- **coding-datagen**: Validate public task staging
  ([#1559](https://github.com/ditto-assistant/ditto-subnet/pull/1559),
  [`7d963d0`](https://github.com/ditto-assistant/ditto-subnet/commit/7d963d0a548605a4da61b069076f22e850ab4eaf))

- **coding-release**: Publish public v2 practice artifacts
  ([#1563](https://github.com/ditto-assistant/ditto-subnet/pull/1563),
  [`c8b8dff`](https://github.com/ditto-assistant/ditto-subnet/commit/c8b8dffac8686b93831f5852ce2ddf0d01c561f7))


## v0.196.0 (2026-09-04)

### Documentation

- **coding**: Propose immutable weighted activation
  ([#1544](https://github.com/ditto-assistant/ditto-subnet/pull/1544),
  [`04a75e8`](https://github.com/ditto-assistant/ditto-subnet/commit/04a75e8db952caf2fe78224b3c50cac5dcf16165))

### Features

- **backroom**: Expose coding-memory shadow diagnostics
  ([#1542](https://github.com/ditto-assistant/ditto-subnet/pull/1542),
  [`567fcbb`](https://github.com/ditto-assistant/ditto-subnet/commit/567fcbb257813b54a86bcee7085b3013449ab99d))

- **coding**: Add adversarial scoring baselines
  ([#1543](https://github.com/ditto-assistant/ditto-subnet/pull/1543),
  [`09a433e`](https://github.com/ditto-assistant/ditto-subnet/commit/09a433ed2b41661d3d5a651bfc6889c7c55bff76))


## v0.195.0 (2026-09-04)

### Features

- **coding-contract**: Add v2 counterfactual schemas
  ([#1537](https://github.com/ditto-assistant/ditto-subnet/pull/1537),
  [`5e475f9`](https://github.com/ditto-assistant/ditto-subnet/commit/5e475f917cdea7c69098afc8a8d479b0aecf5a74))

- **coding-datagen**: Compile matched V0-V4 groups
  ([#1538](https://github.com/ditto-assistant/ditto-subnet/pull/1538),
  [`7b8b723`](https://github.com/ditto-assistant/ditto-subnet/commit/7b8b723aa12b0c8d76b5558f855671bf1dae0c90))

- **coding-terminal**: Aggregate monotone v2 evidence
  ([#1541](https://github.com/ditto-assistant/ditto-subnet/pull/1541),
  [`5cc9d57`](https://github.com/ditto-assistant/ditto-subnet/commit/5cc9d57ad3a5ea663d937de07828c5f8092e61a9))

- **platform**: Issue blinded counterfactual assignments
  ([#1539](https://github.com/ditto-assistant/ditto-subnet/pull/1539),
  [`bed9493`](https://github.com/ditto-assistant/ditto-subnet/commit/bed9493be5f092f40db1a10e9d284bc35e459501))

- **validator**: Execute v2 replicated conditions
  ([#1540](https://github.com/ditto-assistant/ditto-subnet/pull/1540),
  [`a7893d2`](https://github.com/ditto-assistant/ditto-subnet/commit/a7893d23827743a1a96abbab1bb4919a4e2add0f))


## v0.194.0 (2026-09-04)

### Documentation

- **coding**: Define Hippius metadata and recovery policy
  ([#1535](https://github.com/ditto-assistant/ditto-subnet/pull/1535),
  [`dd369c9`](https://github.com/ditto-assistant/ditto-subnet/commit/dd369c93793f006146afe8799e5edc2907517145))

- **coding**: Define monotone memory scoring v2
  ([#1536](https://github.com/ditto-assistant/ditto-subnet/pull/1536),
  [`f70392b`](https://github.com/ditto-assistant/ditto-subnet/commit/f70392bbfe67e8ece74c6e83b7ff88fab958dd15))

### Features

- **coding**: Add optional Hippius Object Lock canary
  ([#1534](https://github.com/ditto-assistant/ditto-subnet/pull/1534),
  [`4bd0120`](https://github.com/ditto-assistant/ditto-subnet/commit/4bd0120b1df00d41d3a3651de784d03aa20f0ec7))

- **coding**: Measure Hippius credential revocation
  ([#1533](https://github.com/ditto-assistant/ditto-subnet/pull/1533),
  [`cadd26e`](https://github.com/ditto-assistant/ditto-subnet/commit/cadd26ecafc55c9e5ce2eec3f0a3df6179f64e33))


## v0.193.0 (2026-09-04)

### Documentation

- **coding**: Define Hippius operational profiles
  ([#1531](https://github.com/ditto-assistant/ditto-subnet/pull/1531),
  [`fcd4535`](https://github.com/ditto-assistant/ditto-subnet/commit/fcd453579fbbdbb5529665fcb44a848d7b327633))

### Features

- **agents**: Add Hippius token lifecycle skill
  ([#1545](https://github.com/ditto-assistant/ditto-subnet/pull/1545),
  [`517314d`](https://github.com/ditto-assistant/ditto-subnet/commit/517314db8395a0c5b0f4867ab381fab36ca55113))

- **coding**: Version Hippius provider profile receipts
  ([#1532](https://github.com/ditto-assistant/ditto-subnet/pull/1532),
  [`09d2457`](https://github.com/ditto-assistant/ditto-subnet/commit/09d24576e43db860e4bc2ce2df356f4e4f4451bb))


## v0.192.1 (2026-09-03)

### Bug Fixes

- **tests**: Refresh Hippius unwrap fixture clock
  ([#1528](https://github.com/ditto-assistant/ditto-subnet/pull/1528),
  [`3acb5ee`](https://github.com/ditto-assistant/ditto-subnet/commit/3acb5eee1fc5f5b5dc3b957be7acd31c16b73e4c))


## v0.192.0 (2026-09-03)

### Features

- **coding**: Add Hippius storage capability probe
  ([#1497](https://github.com/ditto-assistant/ditto-subnet/pull/1497),
  [`cb077dd`](https://github.com/ditto-assistant/ditto-subnet/commit/cb077ddf73083644250c61288b25525053cb8b25))

- **coding**: Bind Hippius custody and recovery
  ([#1507](https://github.com/ditto-assistant/ditto-subnet/pull/1507),
  [`3751439`](https://github.com/ditto-assistant/ditto-subnet/commit/37514399bcf924704b013e573c778654f1694169))

- **coding**: Encrypt Hippius private input transport
  ([#1499](https://github.com/ditto-assistant/ditto-subnet/pull/1499),
  [`d3e3407`](https://github.com/ditto-assistant/ditto-subnet/commit/d3e3407f8b9a705cbf5daba9be614ce17627a3f6))

- **coding**: Isolate Hippius canary unwrap
  ([#1525](https://github.com/ditto-assistant/ditto-subnet/pull/1525),
  [`5a4f954`](https://github.com/ditto-assistant/ditto-subnet/commit/5a4f954342fd22ce89b3239dbf1c980a644689e8))

- **coding**: Mediate sealed Hippius evidence
  ([#1504](https://github.com/ditto-assistant/ditto-subnet/pull/1504),
  [`1256a0c`](https://github.com/ditto-assistant/ditto-subnet/commit/1256a0cbba24069694d79d3f9d7693a0a25615a1))

- **coding**: Package Hippius canary helpers
  ([#1524](https://github.com/ditto-assistant/ditto-subnet/pull/1524),
  [`4a6df88`](https://github.com/ditto-assistant/ditto-subnet/commit/4a6df88b4ed9838c8913d83c3571efdb1166d6de))

- **coding**: Publish encrypted Hippius private inputs
  ([#1501](https://github.com/ditto-assistant/ditto-subnet/pull/1501),
  [`1ab3c65`](https://github.com/ditto-assistant/ditto-subnet/commit/1ab3c65d39709cb973bfebdcaae4729a4257ffee))

- **coding**: Retrieve ticket-bound Hippius private inputs
  ([#1503](https://github.com/ditto-assistant/ditto-subnet/pull/1503),
  [`93a25ed`](https://github.com/ditto-assistant/ditto-subnet/commit/93a25edf27939fd460e6c58cfa8e507ffc75d0c4))

- **coding**: Stage Hippius single-validator canary
  ([#1513](https://github.com/ditto-assistant/ditto-subnet/pull/1513),
  [`dea5a6a`](https://github.com/ditto-assistant/ditto-subnet/commit/dea5a6aa2a29c379df1ff62e1f83be1cee61893e))

- **coding**: Wire Hippius canary operator
  ([#1517](https://github.com/ditto-assistant/ditto-subnet/pull/1517),
  [`3369e4a`](https://github.com/ditto-assistant/ditto-subnet/commit/3369e4a2f393bfaa00c73be11a64beec7c43ab0d))


## v0.191.0 (2026-09-03)

### Features

- **coding**: Add ticket-bound S3 artifact canary
  ([#1492](https://github.com/ditto-assistant/ditto-subnet/pull/1492),
  [`ce875e2`](https://github.com/ditto-assistant/ditto-subnet/commit/ce875e29f5a77986ea6963e13c1e2da6ba6411fe))


## v0.190.0 (2026-09-03)

### Features

- **infra**: Add coding executor canary runner
  ([#1489](https://github.com/ditto-assistant/ditto-subnet/pull/1489),
  [`e197d01`](https://github.com/ditto-assistant/ditto-subnet/commit/e197d01fd36948f82075cc19b85c10420c92334a))


## v0.189.0 (2026-09-03)

### Features

- **validator**: Add coding executor connectivity canary
  ([#1488](https://github.com/ditto-assistant/ditto-subnet/pull/1488),
  [`f621ea1`](https://github.com/ditto-assistant/ditto-subnet/commit/f621ea1e51840c28b460e5e269f4f2206328a0cf))


## v0.188.0 (2026-09-03)

### Features

- **validator**: Add coding executor mTLS publication client
  ([#1485](https://github.com/ditto-assistant/ditto-subnet/pull/1485),
  [`22198fd`](https://github.com/ditto-assistant/ditto-subnet/commit/22198fd5354a5ab313a40315a23847eeadd4acb3))

- **validator**: Wire coding executor mTLS runtime
  ([#1487](https://github.com/ditto-assistant/ditto-subnet/pull/1487),
  [`78d20ef`](https://github.com/ditto-assistant/ditto-subnet/commit/78d20ef0754d780566a16999c5a5129f0b758f63))


## v0.187.0 (2026-09-03)

### Features

- **coding**: Enforce signed executor control ingress
  ([#1481](https://github.com/ditto-assistant/ditto-subnet/pull/1481),
  [`00c5866`](https://github.com/ditto-assistant/ditto-subnet/commit/00c5866a26c30fda68b728b1e4cb2de6b022830c))

- **infra**: Add coding executor mTLS transport
  ([#1483](https://github.com/ditto-assistant/ditto-subnet/pull/1483),
  [`c68f645`](https://github.com/ditto-assistant/ditto-subnet/commit/c68f6455538ef6ee9e3b94ded2e7a617b81f03f5))

- **validator**: Add coding executor mTLS supervisor client
  ([#1484](https://github.com/ditto-assistant/ditto-subnet/pull/1484),
  [`f623dfe`](https://github.com/ditto-assistant/ditto-subnet/commit/f623dfece048112f8f76ad80c895e6ac970ea628))


## v0.186.0 (2026-09-03)

### Bug Fixes

- **coding**: Land reviewed executor control envelope on main
  ([#1527](https://github.com/ditto-assistant/ditto-subnet/pull/1527),
  [`e1fdb3a`](https://github.com/ditto-assistant/ditto-subnet/commit/e1fdb3a609bf9daf7bc63954945ccbd0a28b689c))

### Features

- **infra**: Add capability egress guard
  ([#1448](https://github.com/ditto-assistant/ditto-subnet/pull/1448),
  [`2bdc9f3`](https://github.com/ditto-assistant/ditto-subnet/commit/2bdc9f3af4ea57f6d593d1635a43b28e26991e1d))

- **infra**: Add capability ingress guard
  ([#1449](https://github.com/ditto-assistant/ditto-subnet/pull/1449),
  [`012e6ba`](https://github.com/ditto-assistant/ditto-subnet/commit/012e6ba515cac8abd0bc8d3c3a59a6914f5aa179))

- **infra**: Install attested scorer service
  ([#1450](https://github.com/ditto-assistant/ditto-subnet/pull/1450),
  [`03c8f4e`](https://github.com/ditto-assistant/ditto-subnet/commit/03c8f4ea4c2101e46b8f970a42e8461d128f2c45))

- **infra**: Materialize scorer runtime
  ([#1447](https://github.com/ditto-assistant/ditto-subnet/pull/1447),
  [`f3ca0bb`](https://github.com/ditto-assistant/ditto-subnet/commit/f3ca0bb67bf51ef4a71f213102bcaaf741aa50e9))

- **infra**: Stage scorer mtls identity
  ([#1452](https://github.com/ditto-assistant/ditto-subnet/pull/1452),
  [`fb18066`](https://github.com/ditto-assistant/ditto-subnet/commit/fb18066368c65192023c3dc68df04ba678393632))


## v0.185.1 (2026-09-03)

### Bug Fixes

- **coding**: Complete scorer runtime image
  ([#1446](https://github.com/ditto-assistant/ditto-subnet/pull/1446),
  [`5420021`](https://github.com/ditto-assistant/ditto-subnet/commit/542002184c2a58c1d0245291c08f0ba70114d34d))


## v0.185.0 (2026-09-03)

### Features

- **infra**: Load and attest scorer image
  ([#1444](https://github.com/ditto-assistant/ditto-subnet/pull/1444),
  [`be1cadc`](https://github.com/ditto-assistant/ditto-subnet/commit/be1cadc03bd366e13dcbf69615e1bb54a567c44c))

- **infra**: Stage verified scorer bundle
  ([#1442](https://github.com/ditto-assistant/ditto-subnet/pull/1442),
  [`b3412ec`](https://github.com/ditto-assistant/ditto-subnet/commit/b3412ecb4bd53a28c676ccb6dc0b0432814f0b7c))


## v0.184.0 (2026-09-03)

### Features

- **release**: Export scorer OCI bundle
  ([#1440](https://github.com/ditto-assistant/ditto-subnet/pull/1440),
  [`a017c76`](https://github.com/ditto-assistant/ditto-subnet/commit/a017c767c3b855128aa0f5923bad2bba1c43a25a))


## v0.183.0 (2026-09-03)

### Features

- **coding**: Add executor scorer artifact
  ([#1432](https://github.com/ditto-assistant/ditto-subnet/pull/1432),
  [`a89f542`](https://github.com/ditto-assistant/ditto-subnet/commit/a89f54214949b243e7cb37ef2cebce510b902cf1))

- **coding**: Wire executor scorer host
  ([#1434](https://github.com/ditto-assistant/ditto-subnet/pull/1434),
  [`2ea135f`](https://github.com/ditto-assistant/ditto-subnet/commit/2ea135fdea2a4fa929ae059e1142eb4b019dfb4d))

- **infra**: Add attested coding executor client guard
  ([#1430](https://github.com/ditto-assistant/ditto-subnet/pull/1430),
  [`43360e1`](https://github.com/ditto-assistant/ditto-subnet/commit/43360e10abecca14a265c2259796a28ae9343bb7))

- **release**: Add scorer release manifest
  ([#1436](https://github.com/ditto-assistant/ditto-subnet/pull/1436),
  [`9274dbf`](https://github.com/ditto-assistant/ditto-subnet/commit/9274dbfde46fcb1d2c2b8f11e97ae56fe8f8833a))

- **release**: Publish signed scorer image
  ([#1439](https://github.com/ditto-assistant/ditto-subnet/pull/1439),
  [`45e3b46`](https://github.com/ditto-assistant/ditto-subnet/commit/45e3b46d2db8780ceca4cbd26e5434d558c26113))


## v0.182.0 (2026-09-03)

### Features

- **coding**: Fence shadow workers to an exact run
  ([#1418](https://github.com/ditto-assistant/ditto-subnet/pull/1418),
  [`e500b78`](https://github.com/ditto-assistant/ditto-subnet/commit/e500b785b39f755f948d275f9e1d66713bff1fb0))

- **infra**: Add default-off coding executor hosts
  ([#1424](https://github.com/ditto-assistant/ditto-subnet/pull/1424),
  [`6f74b23`](https://github.com/ditto-assistant/ditto-subnet/commit/6f74b239a29a7f54d8ff3e5685c881957336f213))

- **infra**: Add default-off coding shadow controls
  ([#1421](https://github.com/ditto-assistant/ditto-subnet/pull/1421),
  [`123c5e3`](https://github.com/ditto-assistant/ditto-subnet/commit/123c5e324e571d21e2ef48ce942f9c55bc1482c0))

- **infra**: Add rootless coding executor daemon
  ([#1426](https://github.com/ditto-assistant/ditto-subnet/pull/1426),
  [`03872b1`](https://github.com/ditto-assistant/ditto-subnet/commit/03872b186a5137a34aac9e0bc9081ac78abdd199))

- **infra**: Attest loaded coding runtime image
  ([#1429](https://github.com/ditto-assistant/ditto-subnet/pull/1429),
  [`1c90385`](https://github.com/ditto-assistant/ditto-subnet/commit/1c90385052a1307ade7a871f7efa72a953726199))

- **infra**: Stage verified coding runtime bundles
  ([#1427](https://github.com/ditto-assistant/ditto-subnet/pull/1427),
  [`19d4ab8`](https://github.com/ditto-assistant/ditto-subnet/commit/19d4ab80170f37e64d2e5457bf8ecec41fb300d0))


## v0.181.16 (2026-09-02)

### Bug Fixes

- **starter-kit**: Reserve save memory tool name
  ([#1516](https://github.com/ditto-assistant/ditto-subnet/pull/1516),
  [`9a6bb72`](https://github.com/ditto-assistant/ditto-subnet/commit/9a6bb72ba37540d79eb259e705af11ac6fd9cc09))


## v0.181.15 (2026-09-02)

### Bug Fixes

- **screener**: Settle L4 after oracle transport failure
  ([#1515](https://github.com/ditto-assistant/ditto-subnet/pull/1515),
  [`df0de82`](https://github.com/ditto-assistant/ditto-subnet/commit/df0de82222c46cbdc294c9b360d9f0fd7a100393))


## v0.181.14 (2026-09-02)

### Bug Fixes

- **model-relay**: Reject duplicate tool names
  ([#1514](https://github.com/ditto-assistant/ditto-subnet/pull/1514),
  [`95a8506`](https://github.com/ditto-assistant/ditto-subnet/commit/95a8506458b05277156669998e70c0c5fdd86373))


## v0.181.13 (2026-09-02)

### Bug Fixes

- **platform**: Backfill legacy payment USD rates
  ([#1506](https://github.com/ditto-assistant/ditto-subnet/pull/1506),
  [`62e59ac`](https://github.com/ditto-assistant/ditto-subnet/commit/62e59ac5a8eec3de27db5c2c75d8b8bab7f927cf))

- **screener**: Mirror scorer provider fallback
  ([`366ac4a`](https://github.com/ditto-assistant/ditto-subnet/commit/366ac4aa412b5a89d28526ec3a9a73df15f17917))


## v0.181.12 (2026-09-02)

### Bug Fixes

- **model-relay**: Recover embedding backpressure
  ([#1510](https://github.com/ditto-assistant/ditto-subnet/pull/1510),
  [`cca85ee`](https://github.com/ditto-assistant/ditto-subnet/commit/cca85ee4ef8dbbc68694e13e4065086a6d36dfff))

- **screener**: Retain safe oracle HTTP diagnostics
  ([#1511](https://github.com/ditto-assistant/ditto-subnet/pull/1511),
  [`e0ec3cc`](https://github.com/ditto-assistant/ditto-subnet/commit/e0ec3cc1097c8e392a372ca2d143ae2a1eb02d81))


## v0.181.11 (2026-09-02)

### Bug Fixes

- **dashboard**: Label automated adjudication accurately
  ([#1496](https://github.com/ditto-assistant/ditto-subnet/pull/1496),
  [`792deb4`](https://github.com/ditto-assistant/ditto-subnet/commit/792deb4bf6c5a10665cc1f646a582bf4c3c67f8d))


## v0.181.10 (2026-09-02)

### Bug Fixes

- **model-relay**: Adapt aggregate Groq requests
  ([#1509](https://github.com/ditto-assistant/ditto-subnet/pull/1509),
  [`046c76b`](https://github.com/ditto-assistant/ditto-subnet/commit/046c76b48d5689a37d38596dd7558acc83c81b94))


## v0.181.9 (2026-09-02)

### Bug Fixes

- **model-relay**: Adapt Groq tool requests
  ([#1508](https://github.com/ditto-assistant/ditto-subnet/pull/1508),
  [`f30e01a`](https://github.com/ditto-assistant/ditto-subnet/commit/f30e01a91fc66803a9d36185a2d17954903399f0))


## v0.181.8 (2026-09-02)

### Bug Fixes

- **dashboard**: Group screener workers by host
  ([#1453](https://github.com/ditto-assistant/ditto-subnet/pull/1453),
  [`c17dc2e`](https://github.com/ditto-assistant/ditto-subnet/commit/c17dc2e35dcb3f2d6f7ea50a724ca705a1cb77c5))


## v0.181.7 (2026-09-02)

### Bug Fixes

- **screener**: Drop superseded adjudication bindings
  ([`e454400`](https://github.com/ditto-assistant/ditto-subnet/commit/e454400252a0a9d6c248b4f070660bedc47a936c))


## v0.181.6 (2026-09-02)

### Bug Fixes

- **backroom**: Expose screening failure diagnostics
  ([`c4c90e9`](https://github.com/ditto-assistant/ditto-subnet/commit/c4c90e93e8a7aa75a95b82446691e47d1682e5af))


## v0.181.5 (2026-09-02)

### Bug Fixes

- **screener**: Settle pre-verdict worker failures
  ([`852f760`](https://github.com/ditto-assistant/ditto-subnet/commit/852f7600c72f1b88ae5f966860832ebdbb6494d2))


## v0.181.4 (2026-09-02)

### Bug Fixes

- **screener**: Intercept hardcoded OpenRouter during screening
  ([`d89efad`](https://github.com/ditto-assistant/ditto-subnet/commit/d89efad0275349aced30db2cffbc81aea9e19af7))


## v0.181.3 (2026-09-02)

### Bug Fixes

- **model-relay**: Verify trace uploads against their sha256 before trusting a 2xx
  ([#1490](https://github.com/ditto-assistant/ditto-subnet/pull/1490),
  [`4bb0527`](https://github.com/ditto-assistant/ditto-subnet/commit/4bb0527f66d82a258babe06f0c3dd40b6ccf73b1))

### Documentation

- **coding**: Select Hippius-only private data plane
  ([`2800c83`](https://github.com/ditto-assistant/ditto-subnet/commit/2800c830cd19c4b429613f4aeba8b6f683d29f55))


## v0.181.2 (2026-09-02)

### Bug Fixes

- **model-relay**: Stop trace recovery stealing a live sibling's open file
  ([#1471](https://github.com/ditto-assistant/ditto-subnet/pull/1471),
  [`469c354`](https://github.com/ditto-assistant/ditto-subnet/commit/469c354accc69f44f6b5260cab2e5e358e6e1dce))


## v0.181.1 (2026-09-01)

### Bug Fixes

- **screener**: Bind oracle to claimed benchmark version
  ([`8723017`](https://github.com/ditto-assistant/ditto-subnet/commit/872301708a0fdf38318c8c613d9f8eac503c0ccf))


## v0.181.0 (2026-08-31)

### Features

- **dashboard**: Make the miner panel a profile, distinct from the submission panel
  ([#1451](https://github.com/ditto-assistant/ditto-subnet/pull/1451),
  [`7de6e18`](https://github.com/ditto-assistant/ditto-subnet/commit/7de6e1854042d8d8bc627dda8669accb5611564c))


## v0.180.0 (2026-08-31)

### Features

- **screener**: Window scored policy rescreens
  ([#1445](https://github.com/ditto-assistant/ditto-subnet/pull/1445),
  [`fa2f0b6`](https://github.com/ditto-assistant/ditto-subnet/commit/fa2f0b6e1f022b3868991348591623def247664f))


## v0.179.9 (2026-08-31)

### Bug Fixes

- **screener**: Format terra review config
  ([#1443](https://github.com/ditto-assistant/ditto-subnet/pull/1443),
  [`63b09ed`](https://github.com/ditto-assistant/ditto-subnet/commit/63b09ed32ff21e3998a9cae5ab49d81e87272e62))

- **screener**: Use terra for l2 review
  ([#1441](https://github.com/ditto-assistant/ditto-subnet/pull/1441),
  [`23711dd`](https://github.com/ditto-assistant/ditto-subnet/commit/23711ddecc25610d804eb495f02a062fed081714))


## v0.179.8 (2026-08-31)

### Bug Fixes

- **platform**: Exclude terminal rejections from policy rescreens
  ([#1437](https://github.com/ditto-assistant/ditto-subnet/pull/1437),
  [`533c606`](https://github.com/ditto-assistant/ditto-subnet/commit/533c606bb4f61875eb3fdee287f6f3818f06811d))

- **screener**: Finalize bounded review turns
  ([#1438](https://github.com/ditto-assistant/ditto-subnet/pull/1438),
  [`11f4a83`](https://github.com/ditto-assistant/ditto-subnet/commit/11f4a836184e587b2d1dbd3f1974d69b08613d4e))


## v0.179.7 (2026-08-31)

### Bug Fixes

- **screener**: Bound L2 review model turns
  ([#1433](https://github.com/ditto-assistant/ditto-subnet/pull/1433),
  [`9e3a86a`](https://github.com/ditto-assistant/ditto-subnet/commit/9e3a86a5623646da53ab83b8461bb74224ddaf03))


## v0.179.6 (2026-08-31)

### Bug Fixes

- **screener**: Fail over bounded review completions
  ([#1431](https://github.com/ditto-assistant/ditto-subnet/pull/1431),
  [`6aa4cbf`](https://github.com/ditto-assistant/ditto-subnet/commit/6aa4cbf33fdf91ebdc8a629b338c9970fc13496f))


## v0.179.5 (2026-08-31)

### Bug Fixes

- **dashboard**: Show serialized manual reviews
  ([#1423](https://github.com/ditto-assistant/ditto-subnet/pull/1423),
  [`ffe1cdd`](https://github.com/ditto-assistant/ditto-subnet/commit/ffe1cdd612d7ecde5351cc9d80e995ff3212d8d4))

- **platform**: Retain top-down rescoring after policy activation
  ([`e3a001a`](https://github.com/ditto-assistant/ditto-subnet/commit/e3a001a8918deb6320673e48f483647eff2d9b4f))


## v0.179.4 (2026-08-31)

### Bug Fixes

- **screener**: Preserve review failure evidence
  ([#1425](https://github.com/ditto-assistant/ditto-subnet/pull/1425),
  [`a2e80b2`](https://github.com/ditto-assistant/ditto-subnet/commit/a2e80b23bb05ae558f6daf618ecb30c011c4797e))


## v0.179.3 (2026-08-31)

### Bug Fixes

- **screener**: Decide retained review evidence once
  ([#1420](https://github.com/ditto-assistant/ditto-subnet/pull/1420),
  [`ea22b14`](https://github.com/ditto-assistant/ditto-subnet/commit/ea22b145a8ffa401e5897b4cfeac3994ddc89951))


## v0.179.2 (2026-08-31)

### Bug Fixes

- **screener**: Settle exhausted review evidence promptly
  ([#1419](https://github.com/ditto-assistant/ditto-subnet/pull/1419),
  [`0d131f6`](https://github.com/ditto-assistant/ditto-subnet/commit/0d131f6c09407590a27ba99501858c017c691e73))


## v0.179.1 (2026-08-31)

### Bug Fixes

- **screener**: Start review in policy-only rescreens
  ([#1417](https://github.com/ditto-assistant/ditto-subnet/pull/1417),
  [`0c7e8e7`](https://github.com/ditto-assistant/ditto-subnet/commit/0c7e8e721f64b0684d9ff1c147fe10942e1c9cbd))


## v0.179.0 (2026-08-31)

### Bug Fixes

- **screener**: Isolate policy canaries
  ([#1416](https://github.com/ditto-assistant/ditto-subnet/pull/1416),
  [`07c5d7f`](https://github.com/ditto-assistant/ditto-subnet/commit/07c5d7f5f3dd6d1e2ab9a824c11ea24e78afa663))

### Features

- **platform**: Add default-off coding ticket sets
  ([`14f96d4`](https://github.com/ditto-assistant/ditto-subnet/commit/14f96d4edc0b1b17a018762c1bcb7d2772eb277c))


## v0.178.1 (2026-08-31)

### Bug Fixes

- **platform**: Restrict policy canary prefix
  ([`c818889`](https://github.com/ditto-assistant/ditto-subnet/commit/c8188897ce2c8dbaca8981b68a6f0c6a1e696e47))

- **platform**: Retain scores during policy rescreen
  ([`e31bb8a`](https://github.com/ditto-assistant/ditto-subnet/commit/e31bb8ade241a6331bc5b0521071a4a776357fa8))

- **platform**: Stamp terminal policy rescreens
  ([`b77a641`](https://github.com/ditto-assistant/ditto-subnet/commit/b77a641169bee63fe542d378bc9d7fbb4b7a6a62))


## v0.178.0 (2026-08-31)

### Bug Fixes

- **screener**: Bind adjudication to review policy
  ([`843f28f`](https://github.com/ditto-assistant/ditto-subnet/commit/843f28f30711fa60cdddee1b174854c54620adbc))

### Features

- **platform**: Add default-off shadow reconciliation
  ([`2a975d4`](https://github.com/ditto-assistant/ditto-subnet/commit/2a975d4418fdda9f75cf5cc3e81d43fcdeb0c385))


## v0.177.19 (2026-08-31)

### Bug Fixes

- **platform**: Defer lexical resubmissions to source review
  ([#1412](https://github.com/ditto-assistant/ditto-subnet/pull/1412),
  [`f566bc4`](https://github.com/ditto-assistant/ditto-subnet/commit/f566bc4672106a9b8e5b967220e78d8a4db531cb))


## v0.177.18 (2026-08-31)

### Bug Fixes

- **screener**: Provision worker state during fleet scale-up
  ([#1411](https://github.com/ditto-assistant/ditto-subnet/pull/1411),
  [`07657f1`](https://github.com/ditto-assistant/ditto-subnet/commit/07657f1d32230974da1d748737524d5bf406c970))

- **validator**: Reduce continual retest seed cap
  ([#1410](https://github.com/ditto-assistant/ditto-subnet/pull/1410),
  [`de8af68`](https://github.com/ditto-assistant/ditto-subnet/commit/de8af683ce1c77cc200529ebca198cbc7d642380))


## v0.177.17 (2026-08-31)

### Bug Fixes

- **screener**: Fail fast when harness exits
  ([`9e67739`](https://github.com/ditto-assistant/ditto-subnet/commit/9e677398ac48c9a75a249eebbc32fe4c1fbad6ee))


## v0.177.16 (2026-08-31)

### Bug Fixes

- **backroom**: Retain concurrent screener workers
  ([#1408](https://github.com/ditto-assistant/ditto-subnet/pull/1408),
  [`6cdad58`](https://github.com/ditto-assistant/ditto-subnet/commit/6cdad582e1c32d6c4924f07ba095d36e112b0caa))


## v0.177.15 (2026-08-31)

### Bug Fixes

- **screener**: Expose persistent worker capacity
  ([#1407](https://github.com/ditto-assistant/ditto-subnet/pull/1407),
  [`8600fb9`](https://github.com/ditto-assistant/ditto-subnet/commit/8600fb9b61936ff77842c04331bd9cd72b7dcf84))


## v0.177.14 (2026-08-31)

### Bug Fixes

- **screener**: Persist local private build diagnostics
  ([#1406](https://github.com/ditto-assistant/ditto-subnet/pull/1406),
  [`c6c65eb`](https://github.com/ditto-assistant/ditto-subnet/commit/c6c65eb823600c74564ad71629320af5ceb0f82f))


## v0.177.13 (2026-08-31)

### Bug Fixes

- **screener**: Persist signed source review notes
  ([#1405](https://github.com/ditto-assistant/ditto-subnet/pull/1405),
  [`c695c0c`](https://github.com/ditto-assistant/ditto-subnet/commit/c695c0c5ae8bf7081c93886d339913bda85de99f))


## v0.177.12 (2026-08-31)

### Bug Fixes

- **screener**: Keep local reviews on the worker
  ([#1404](https://github.com/ditto-assistant/ditto-subnet/pull/1404),
  [`274da52`](https://github.com/ditto-assistant/ditto-subnet/commit/274da528d9ae9c33c10af87b165f3f613f026c3f))


## v0.177.11 (2026-08-31)

### Bug Fixes

- **platform**: Retain node scope for screener canaries
  ([#1403](https://github.com/ditto-assistant/ditto-subnet/pull/1403),
  [`f840ef3`](https://github.com/ditto-assistant/ditto-subnet/commit/f840ef3a8f86d5df7a7891eda92d1c3c15104d9c))


## v0.177.10 (2026-08-31)

### Bug Fixes

- **screener**: Bound GCE watchdog at zero capacity
  ([#1402](https://github.com/ditto-assistant/ditto-subnet/pull/1402),
  [`b452c8e`](https://github.com/ditto-assistant/ditto-subnet/commit/b452c8ea155b4e2c50f03b360a3d90feaaf3b6cf))


## v0.177.9 (2026-08-31)

### Bug Fixes

- **screener**: Honor the L4 completion budget
  ([#1401](https://github.com/ditto-assistant/ditto-subnet/pull/1401),
  [`7378cd6`](https://github.com/ditto-assistant/ditto-subnet/commit/7378cd680334a9da02cc946af74c1790697ea5df))


## v0.177.8 (2026-08-31)

### Bug Fixes

- **screener**: Share fake gateway with rootless Docker
  ([#1400](https://github.com/ditto-assistant/ditto-subnet/pull/1400),
  [`580c349`](https://github.com/ditto-assistant/ditto-subnet/commit/580c349c1868e05d588f8df90afc95b248b43358))


## v0.177.7 (2026-08-31)

### Bug Fixes

- **screener**: Harden Hetzner local BuildKit
  ([#1398](https://github.com/ditto-assistant/ditto-subnet/pull/1398),
  [`db18465`](https://github.com/ditto-assistant/ditto-subnet/commit/db184652aecf3550835c6eb602c3f6312a792d95))


## v0.177.6 (2026-08-31)

### Bug Fixes

- **platform**: Accept node-scoped screener verdicts
  ([#1397](https://github.com/ditto-assistant/ditto-subnet/pull/1397),
  [`d3a3c2e`](https://github.com/ditto-assistant/ditto-subnet/commit/d3a3c2e5adf37c6ed49cd7f644eea8ff673b39c7))


## v0.177.5 (2026-08-31)

### Bug Fixes

- **screener**: Keep Hetzner fleet builds local
  ([#1396](https://github.com/ditto-assistant/ditto-subnet/pull/1396),
  [`83f3b10`](https://github.com/ditto-assistant/ditto-subnet/commit/83f3b10911718aefd4fe6a25f33538aa7839125c))


## v0.177.4 (2026-08-31)

### Bug Fixes

- **screener**: Bound court to reserved lease window
  ([#1395](https://github.com/ditto-assistant/ditto-subnet/pull/1395),
  [`9aba38c`](https://github.com/ditto-assistant/ditto-subnet/commit/9aba38ca8ca836cf515d711f7e92daa412463a7e))


## v0.177.3 (2026-08-31)

### Bug Fixes

- **platform**: Bind active coding certifications to terminal settlements
  ([`d94ccc3`](https://github.com/ditto-assistant/ditto-subnet/commit/d94ccc376bde002d332cc83e84670745f08d6a78))


## v0.177.2 (2026-08-31)

### Bug Fixes

- **screener**: Claim node-scoped canaries
  ([#1393](https://github.com/ditto-assistant/ditto-subnet/pull/1393),
  [`c02adaa`](https://github.com/ditto-assistant/ditto-subnet/commit/c02adaa4ba0ea10ebea2514528007e7361edff02))


## v0.177.1 (2026-08-31)

### Bug Fixes

- **screener**: Bind local workers to node reviews
  ([`a5e8af8`](https://github.com/ditto-assistant/ditto-subnet/commit/a5e8af808dec245da4111dee0b7697a0559407e4))


## v0.177.0 (2026-08-31)

### Features

- **dittobench**: Bind certified canary receipts to the settled Luna ledger
  ([`e1394a9`](https://github.com/ditto-assistant/ditto-subnet/commit/e1394a984456514131f18cff74e257849164df16))


## v0.176.2 (2026-08-31)

### Bug Fixes

- **screener**: Authorize persistent worker heartbeats
  ([`291f6fe`](https://github.com/ditto-assistant/ditto-subnet/commit/291f6fed4a07e92337566af5a6741add70b04ab2))


## v0.176.1 (2026-08-31)

### Bug Fixes

- **screener**: Preserve local review liveness
  ([`df0460c`](https://github.com/ditto-assistant/ditto-subnet/commit/df0460c1abd24011230c35975da9ff352e87df11))


## v0.176.0 (2026-08-31)

### Bug Fixes

- **screener**: Expose concurrent fleet worker visibility
  ([`71676bd`](https://github.com/ditto-assistant/ditto-subnet/commit/71676bdca564e58c5c9bef190de3759760a73b28))

### Features

- **dittobench**: Settle public-canary inference on the locked Luna route
  ([`a71978f`](https://github.com/ditto-assistant/ditto-subnet/commit/a71978f30d5167c8b01f10171744ea42c5b2c980))


## v0.175.1 (2026-08-30)

### Bug Fixes

- **screener**: Bind adjudicator canaries to attempts
  ([#1387](https://github.com/ditto-assistant/ditto-subnet/pull/1387),
  [`61eb343`](https://github.com/ditto-assistant/ditto-subnet/commit/61eb343420ab498dd3e97889320bf8c76c794a85))


## v0.175.0 (2026-08-30)

### Bug Fixes

- **platform**: Stage relay artifacts through a direct GCS insert
  ([#1386](https://github.com/ditto-assistant/ditto-subnet/pull/1386),
  [`0f12227`](https://github.com/ditto-assistant/ditto-subnet/commit/0f1222742bee0cf0aea3af3a88f2444ea07b1f8c))

- **screener**: Fence legacy GCP claims behind controller
  ([#1384](https://github.com/ditto-assistant/ditto-subnet/pull/1384),
  [`7ddc554`](https://github.com/ditto-assistant/ditto-subnet/commit/7ddc5544d344aeb6c0d4b434e02f876c05beca4f))

### Features

- **dittobench**: Observe public-canary inference via the coding relay
  ([`c3af669`](https://github.com/ditto-assistant/ditto-subnet/commit/c3af6691ec5d28df3f2574b53978f6414a55394b))


## v0.174.4 (2026-08-30)

### Bug Fixes

- **platform**: Time each relay release phase on the host
  ([#1383](https://github.com/ditto-assistant/ditto-subnet/pull/1383),
  [`cb72831`](https://github.com/ditto-assistant/ditto-subnet/commit/cb72831604e79d6244b0706a99e27a788c4f9e8c))


## v0.174.3 (2026-08-30)

### Performance Improvements

- **coding-starter-kit**: Keep kit caches warm within the repository budget
  ([#1378](https://github.com/ditto-assistant/ditto-subnet/pull/1378),
  [`3892575`](https://github.com/ditto-assistant/ditto-subnet/commit/38925753440fa9235621cc99290149a79b580378))


## v0.174.2 (2026-08-30)

### Bug Fixes

- **screener**: Normalize tagged remote image archives
  ([#1381](https://github.com/ditto-assistant/ditto-subnet/pull/1381),
  [`91b0518`](https://github.com/ditto-assistant/ditto-subnet/commit/91b051838ef2159165d3d683acbb5d03e1f6b18b))


## v0.174.1 (2026-08-30)

### Bug Fixes

- **screener**: Keep Hetzner verdicts worker-owned
  ([#1380](https://github.com/ditto-assistant/ditto-subnet/pull/1380),
  [`bd6ea21`](https://github.com/ditto-assistant/ditto-subnet/commit/bd6ea2169623240a386f276852ce65183c9f4210))


## v0.174.0 (2026-08-30)

### Features

- **dittobench**: Run public canary through codingcertifier
  ([`7378c22`](https://github.com/ditto-assistant/ditto-subnet/commit/7378c221db470709a6005c006c1f087e7eb2a100))


## v0.173.1 (2026-08-30)

### Bug Fixes

- **screener**: Defer Hetzner terminal results to worker
  ([#1377](https://github.com/ditto-assistant/ditto-subnet/pull/1377),
  [`915a83e`](https://github.com/ditto-assistant/ditto-subnet/commit/915a83efdb5c1bf7756885cd5271837f1408ed3c))


## v0.173.0 (2026-08-30)

### Features

- **platform**: Bind coding certification receipts to claimed leases
  ([`5102083`](https://github.com/ditto-assistant/ditto-subnet/commit/5102083226a7b385789205c23dd7b5e425c1e4e1))


## v0.172.0 (2026-08-30)

### Bug Fixes

- **screener**: Reconcile stale fleet workers on pull update
  ([#1374](https://github.com/ditto-assistant/ditto-subnet/pull/1374),
  [`3f99ac5`](https://github.com/ditto-assistant/ditto-subnet/commit/3f99ac5c9b9dc87c882c840f3c508bdccdb2118f))

### Features

- **validator**: Run public canary from certification lease
  ([`6abd863`](https://github.com/ditto-assistant/ditto-subnet/commit/6abd86319218b075e17ec873e41d9e80e1014933))

### Performance Improvements

- **ci**: Share one sharded root verifier between PR CI and release
  ([#1366](https://github.com/ditto-assistant/ditto-subnet/pull/1366),
  [`d6d4b9c`](https://github.com/ditto-assistant/ditto-subnet/commit/d6d4b9c112d8961bc2af1c4a4f62017416acf317))

- **coding-starter-kit**: Cache Rust builds across CI and release gates
  ([#1365](https://github.com/ditto-assistant/ditto-subnet/pull/1365),
  [`23f2858`](https://github.com/ditto-assistant/ditto-subnet/commit/23f28585362a955a0f1b0c9ed42162b693c8a58f))

- **platform**: Split the heaviest endpoint tests into their own shard
  ([#1367](https://github.com/ditto-assistant/ditto-subnet/pull/1367),
  [`fb93c9a`](https://github.com/ditto-assistant/ditto-subnet/commit/fb93c9a72024143eadd25a9ad7078e2e6334ecb7))


## v0.171.1 (2026-08-30)

### Bug Fixes

- **screener**: Report fleet buildkit failures
  ([#1372](https://github.com/ditto-assistant/ditto-subnet/pull/1372),
  [`fc0490e`](https://github.com/ditto-assistant/ditto-subnet/commit/fc0490ef403e6ffe0596550c0832201582001432))

### Chores

- Agent backroom review loop ([#1243](https://github.com/ditto-assistant/ditto-subnet/pull/1243),
  [`1da4b10`](https://github.com/ditto-assistant/ditto-subnet/commit/1da4b10457ad5a2fddeb267c67cf1d3a73159c56))


## v0.171.0 (2026-08-30)

### Bug Fixes

- **backroom**: Scope operator worklists to active generation
  ([#1371](https://github.com/ditto-assistant/ditto-subnet/pull/1371),
  [`85c927f`](https://github.com/ditto-assistant/ditto-subnet/commit/85c927f7a8bff6e26951471ee7171f1e820b2055))

### Features

- **platform**: Persist qualified certification leases
  ([`d0f8a32`](https://github.com/ditto-assistant/ditto-subnet/commit/d0f8a32fa9d27ec09cade06ccc5fe09924aa2f37))


## v0.170.1 (2026-08-30)

### Bug Fixes

- **backroom**: Default operator queues to active generation
  ([#1369](https://github.com/ditto-assistant/ditto-subnet/pull/1369),
  [`6c883bb`](https://github.com/ditto-assistant/ditto-subnet/commit/6c883bb98be8a934977196cb99b9c50dbac94702))


## v0.170.0 (2026-08-30)

### Bug Fixes

- **infra**: Retire static production screener
  ([#1361](https://github.com/ditto-assistant/ditto-subnet/pull/1361),
  [`8db62f8`](https://github.com/ditto-assistant/ditto-subnet/commit/8db62f8b6872a674b59d62c598c056f97cd15656))

- **infra**: Uncouple screener identity from retired pet
  ([#1359](https://github.com/ditto-assistant/ditto-subnet/pull/1359),
  [`8591e74`](https://github.com/ditto-assistant/ditto-subnet/commit/8591e74e371ee1b0ad751178f85f3db08d2903ca))

- **model-relay**: Retry receipt-free provider failures
  ([#1360](https://github.com/ditto-assistant/ditto-subnet/pull/1360),
  [`977a1ec`](https://github.com/ditto-assistant/ditto-subnet/commit/977a1ecf6ce8720c61d95cc10c2c13c0a5acfc80))

- **screener**: Include oracle bench version
  ([#1362](https://github.com/ditto-assistant/ditto-subnet/pull/1362),
  [`655dce1`](https://github.com/ditto-assistant/ditto-subnet/commit/655dce1b195e5a9e85f934d16e31029559cfdeaa))

- **screener**: Preserve remote review settlement grace
  ([#1358](https://github.com/ditto-assistant/ditto-subnet/pull/1358),
  [`2fa32e3`](https://github.com/ditto-assistant/ditto-subnet/commit/2fa32e30ffc110b6beccb0e481a4b3dd62cc85fb))

- **screener**: Use BuildKit in fleet guests
  ([#1363](https://github.com/ditto-assistant/ditto-subnet/pull/1363),
  [`ca96bbf`](https://github.com/ditto-assistant/ditto-subnet/commit/ca96bbf1e57f8bbc63ce6ef2aaefd90ea7acbb20))

### Chores

- Remove stale comments across the monorepo
  ([#1342](https://github.com/ditto-assistant/ditto-subnet/pull/1342),
  [`72369a8`](https://github.com/ditto-assistant/ditto-subnet/commit/72369a8e9dbcc2b0c8cd3ae098b7bff050f5f175))

### Documentation

- **coding**: Define certification trace context
  ([`1dbc5f4`](https://github.com/ditto-assistant/ditto-subnet/commit/1dbc5f49fd56381656303d31008dec9d017dfcbd))

- **coding**: Define private screening policy
  ([`b356886`](https://github.com/ditto-assistant/ditto-subnet/commit/b3568860d192b5e6fb9bf0ab07f8cbe2e01fd52d))

- **coding**: Define qualified certification lease
  ([`a9f9fda`](https://github.com/ditto-assistant/ditto-subnet/commit/a9f9fda637cece0d0943f5b1ac63011e72573979))

### Features

- **coding**: Publish certification canary authority
  ([`19b267f`](https://github.com/ditto-assistant/ditto-subnet/commit/19b267f7570043b518d8341082f6ed3b06e1fb71))

- **miners**: Add unified normal and coding starter
  ([`6841e54`](https://github.com/ditto-assistant/ditto-subnet/commit/6841e54a3849aad6135a4527f9416d790bf3df95))

- **platform**: Define qualified certification lease wire
  ([`8cbaf73`](https://github.com/ditto-assistant/ditto-subnet/commit/8cbaf735838c441d0148a53b56ce0c9924330c48))

- **screening**: Define coding source-screen evidence
  ([`a4e0cb7`](https://github.com/ditto-assistant/ditto-subnet/commit/a4e0cb7334e73a07e3c9cdc08694f6806d9724b7))


## v0.169.0 (2026-08-30)

### Bug Fixes

- **screener**: Execute fleet jobs with exact build errors
  ([#1356](https://github.com/ditto-assistant/ditto-subnet/pull/1356),
  [`fb81dbb`](https://github.com/ditto-assistant/ditto-subnet/commit/fb81dbb1ebca3b5f185b4bae336f89e57a15c8ad))

- **screener**: Preserve fleet build failure stage
  ([#1355](https://github.com/ditto-assistant/ditto-subnet/pull/1355),
  [`55b7f7d`](https://github.com/ditto-assistant/ditto-subnet/commit/55b7f7dd6019539dcad2a74bb155df4681819844))

- **screener**: Preserve fleet build rejection semantics
  ([#1357](https://github.com/ditto-assistant/ditto-subnet/pull/1357),
  [`6f0abc8`](https://github.com/ditto-assistant/ditto-subnet/commit/6f0abc8bcea8fd6f1015629c7e0623f880d54ad6))

### Documentation

- **coding**: Define optional unified miner capability
  ([`9625c77`](https://github.com/ditto-assistant/ditto-subnet/commit/9625c77769ee13630914c4dab358743ff3f2e89e))

### Features

- **coding**: Add private catalog curator verifier
  ([`0152cc3`](https://github.com/ditto-assistant/ditto-subnet/commit/0152cc3094466909d494641a7a20cb2239f0c105))

- **coding**: Add public practice release verifier
  ([`7b03b29`](https://github.com/ditto-assistant/ditto-subnet/commit/7b03b299a5dadcc60c330252f6523291c88e818b))


## v0.168.0 (2026-08-30)

### Bug Fixes

- **dittobench**: Score miner-recovered relay failures
  ([#1345](https://github.com/ditto-assistant/ditto-subnet/pull/1345),
  [`9087931`](https://github.com/ditto-assistant/ditto-subnet/commit/9087931a37b9ad22d4c081177fc95acaa24f53c5))

### Features

- **platform**: Configure private coding catalog storage
  ([`52b6d36`](https://github.com/ditto-assistant/ditto-subnet/commit/52b6d36ab2a34e4ff5ab773584de182bb92fca6d))


## v0.167.1 (2026-08-30)

### Bug Fixes

- **screener**: Support read-only container health checks
  ([#1354](https://github.com/ditto-assistant/ditto-subnet/pull/1354),
  [`44a16c4`](https://github.com/ditto-assistant/ditto-subnet/commit/44a16c405d9c0467c496e143bd61cf1755637fc6))


## v0.167.0 (2026-08-30)

### Features

- **coding**: Wire default-off shadow coding worker
  ([`4abf5f7`](https://github.com/ditto-assistant/ditto-subnet/commit/4abf5f7e9e55ede7f3c391432515fb2b89a371df))


## v0.166.0 (2026-08-30)

### Bug Fixes

- **screener**: Finalize court within short leases
  ([#1353](https://github.com/ditto-assistant/ditto-subnet/pull/1353),
  [`ffb5bd0`](https://github.com/ditto-assistant/ditto-subnet/commit/ffb5bd02f9442c404571a4df159ff2c9cf48f3df))

### Features

- **coding**: Add shadow worker claim and publication handoff
  ([`0d67019`](https://github.com/ditto-assistant/ditto-subnet/commit/0d67019935cbe4c332461e845153e3948850c54e))


## v0.165.0 (2026-08-30)

### Bug Fixes

- **screener**: Reserve time for final adjudication
  ([#1352](https://github.com/ditto-assistant/ditto-subnet/pull/1352),
  [`36157a9`](https://github.com/ditto-assistant/ditto-subnet/commit/36157a9f0b0525bb588b13d03cbbecb899a8f5f1))

### Features

- **coding**: Add private runtime capability adapters
  ([`1f84cad`](https://github.com/ditto-assistant/ditto-subnet/commit/1f84cad84d4ce79bb3a1cb952a0d7b2ecea06a3c))


## v0.164.0 (2026-08-30)

### Features

- **coding**: Bind supervisor execution capabilities
  ([`99031f2`](https://github.com/ditto-assistant/ditto-subnet/commit/99031f24bb02246e7b08e8befe907047d5790410))


## v0.163.1 (2026-08-30)

### Bug Fixes

- **infra**: Isolate analyzer build output
  ([#1351](https://github.com/ditto-assistant/ditto-subnet/pull/1351),
  [`b9c446e`](https://github.com/ditto-assistant/ditto-subnet/commit/b9c446eed927d99665ff90b541b696084d89e0bd))


## v0.163.0 (2026-08-30)

### Features

- **coding**: Compose durable supervisor phase runner
  ([`cb35fc3`](https://github.com/ditto-assistant/ditto-subnet/commit/cb35fc3ce70f65a9fd7597a1da9c528b8c84e655))


## v0.162.1 (2026-08-30)

### Bug Fixes

- **screener**: Survive transient Platform outages
  ([#1350](https://github.com/ditto-assistant/ditto-subnet/pull/1350),
  [`2ded83d`](https://github.com/ditto-assistant/ditto-subnet/commit/2ded83d7e7f415c834ec2ba62dce4e450f3c14ff))


## v0.162.0 (2026-08-30)

### Features

- **coding**: Deliver private execution plans
  ([`55f91c2`](https://github.com/ditto-assistant/ditto-subnet/commit/55f91c2fcc9fa0d34ef87724609d7dd20c147d6a))


## v0.161.0 (2026-08-30)

### Bug Fixes

- **infra**: Enable the local Hetzner review court
  ([#1349](https://github.com/ditto-assistant/ditto-subnet/pull/1349),
  [`7fcc7c9`](https://github.com/ditto-assistant/ditto-subnet/commit/7fcc7c946f0266e387d79171af5c3645725896d1))

### Features

- **coding**: Add shadow supervisor session backend
  ([`98d346e`](https://github.com/ditto-assistant/ditto-subnet/commit/98d346ebc4c13eedfa52ed63df03fc37860fcf4a))

- **coding**: Bind supervisor inference grant exchange
  ([`7e0c8b0`](https://github.com/ditto-assistant/ditto-subnet/commit/7e0c8b01c9f8832e84e276984089c5ef7edbb947))

- **coding**: Define private execution plan contract
  ([`97e9bb2`](https://github.com/ditto-assistant/ditto-subnet/commit/97e9bb2a5a3404570ae2e2db48b10cd6e80a3740))


## v0.160.0 (2026-08-30)

### Features

- **coding**: Add private shadow attempt supervisor
  ([`d0746bd`](https://github.com/ditto-assistant/ditto-subnet/commit/d0746bdff0543e206834f9b3b63638770e2bd33e))


## v0.159.0 (2026-08-30)

### Features

- **coding**: Add durable shadow publication journal
  ([`1d1d922`](https://github.com/ditto-assistant/ditto-subnet/commit/1d1d922b8f7dcf8818564388f2530560bd2d0513))


## v0.158.0 (2026-08-30)

### Bug Fixes

- **backroom**: Accept adjudicator budget
  ([#1348](https://github.com/ditto-assistant/ditto-subnet/pull/1348),
  [`2dfb8e2`](https://github.com/ditto-assistant/ditto-subnet/commit/2dfb8e2b9da573488f6a767abc983c83e38917e9))

### Features

- **coding**: Add shadow inference capability gateway
  ([`e155113`](https://github.com/ditto-assistant/ditto-subnet/commit/e1551139d3602f1beeb035592f3b7de6e3aa0bda))

- **model-relay**: Serve shadow coding Luna dispatches
  ([`f5e541a`](https://github.com/ditto-assistant/ditto-subnet/commit/f5e541abb6d476151abf946700f5b46759e644be))


## v0.157.1 (2026-08-30)

### Bug Fixes

- **release**: Retry controller SSH propagation
  ([#1347](https://github.com/ditto-assistant/ditto-subnet/pull/1347),
  [`965bfa4`](https://github.com/ditto-assistant/ditto-subnet/commit/965bfa41e51ed9123393194645bde09a7fa08876))


## v0.157.0 (2026-08-30)

### Features

- **coding**: Add Platform Luna upstream client
  ([`e4725b7`](https://github.com/ditto-assistant/ditto-subnet/commit/e4725b79d11e4806ce7135ab8a698bb3084130ae))


## v0.156.0 (2026-08-30)

### Features

- **platform**: Persist shadow coding inference requests
  ([`ff2b112`](https://github.com/ditto-assistant/ditto-subnet/commit/ff2b1123f3888dcd28185b826c5a178bd9d47d1c))


## v0.155.3 (2026-08-30)

### Bug Fixes

- **screener**: Make adjudication time-bound
  ([#1346](https://github.com/ditto-assistant/ditto-subnet/pull/1346),
  [`107d09e`](https://github.com/ditto-assistant/ditto-subnet/commit/107d09e1ca6071c2323ae721a601252200f8e522))


## v0.155.2 (2026-08-30)

### Bug Fixes

- **platform**: Terminally hold L4 escalation
  ([#1344](https://github.com/ditto-assistant/ditto-subnet/pull/1344),
  [`271611c`](https://github.com/ditto-assistant/ditto-subnet/commit/271611c203aba52a86dbea39cc6d04e6d8410f6b))


## v0.155.1 (2026-08-30)

### Bug Fixes

- **screener**: Make final adjudication terminal
  ([#1343](https://github.com/ditto-assistant/ditto-subnet/pull/1343),
  [`a59eedd`](https://github.com/ditto-assistant/ditto-subnet/commit/a59eedd14541f75d8f70e477c5fe6a851b85f9cd))


## v0.155.0 (2026-08-30)

### Features

- **platform**: Issue shadow coding inference grants
  ([`36d5549`](https://github.com/ditto-assistant/ditto-subnet/commit/36d55495b47077263263234f4023bc263f511d69))


## v0.154.0 (2026-08-30)

### Bug Fixes

- **screener**: Bind fleet review policy and adjudicator
  ([#1341](https://github.com/ditto-assistant/ditto-subnet/pull/1341),
  [`46d5a16`](https://github.com/ditto-assistant/ditto-subnet/commit/46d5a164232da97e9a3161e189e8e404ab33f942))

### Features

- **coding**: Add durable Luna relay journal
  ([`55df272`](https://github.com/ditto-assistant/ditto-subnet/commit/55df272fd17a4b0955ce9338a6db942588a4abd9))


## v0.153.0 (2026-08-30)

### Features

- **coding**: Add ticket-bound Luna relay core
  ([`31df063`](https://github.com/ditto-assistant/ditto-subnet/commit/31df0633d4d401f12337c3478db246f5fdd43699))


## v0.152.0 (2026-08-30)

### Bug Fixes

- **platform**: Isolate fleet jobs from cloud reaper
  ([#1340](https://github.com/ditto-assistant/ditto-subnet/pull/1340),
  [`762b57c`](https://github.com/ditto-assistant/ditto-subnet/commit/762b57cc501be1bb3e0df9dcb769ae56f0c214e4))

### Features

- **coding**: Define locked Luna relay contract
  ([`c67eda4`](https://github.com/ditto-assistant/ditto-subnet/commit/c67eda431cc49f9b285ca6fb35bbebea43b1132c))


## v0.151.0 (2026-08-30)

### Features

- **coding**: Add scoped memory seed projector
  ([`6afb9b8`](https://github.com/ditto-assistant/ditto-subnet/commit/6afb9b864e75794b255748157022e8e8ad6973cd))


## v0.150.5 (2026-08-30)

### Bug Fixes

- **platform**: Renew screening through active source review
  ([#1339](https://github.com/ditto-assistant/ditto-subnet/pull/1339),
  [`372469b`](https://github.com/ditto-assistant/ditto-subnet/commit/372469bb720223d8207ad8c9e4c7c6065410d1e8))


## v0.150.4 (2026-08-30)

### Bug Fixes

- **screener**: Stage mounted review credentials privately
  ([#1338](https://github.com/ditto-assistant/ditto-subnet/pull/1338),
  [`1380305`](https://github.com/ditto-assistant/ditto-subnet/commit/1380305ce799cd11b0c8af65a35960aa9d123db6))


## v0.150.3 (2026-08-30)

### Bug Fixes

- **screener**: Run fleet source review in image venv
  ([#1337](https://github.com/ditto-assistant/ditto-subnet/pull/1337),
  [`f8a4e6f`](https://github.com/ditto-assistant/ditto-subnet/commit/f8a4e6f0b940159b9bdd87c6d33ab77cb53b49a1))


## v0.150.2 (2026-08-30)

### Bug Fixes

- **scoring**: Recover generated tool argument failures
  ([#1327](https://github.com/ditto-assistant/ditto-subnet/pull/1327),
  [`07b1f0a`](https://github.com/ditto-assistant/ditto-subnet/commit/07b1f0aab9952d36b7ce6bb819e34f9fd3f62b40))


## v0.150.1 (2026-08-30)

### Bug Fixes

- **screener**: Release disposable builder after success
  ([#1334](https://github.com/ditto-assistant/ditto-subnet/pull/1334),
  [`e7282f0`](https://github.com/ditto-assistant/ditto-subnet/commit/e7282f090bce206fc871c01f3c76fa24ad216b09))


## v0.150.0 (2026-08-30)

### Features

- **coding**: Add durable shadow evidence outbox
  ([`ef554aa`](https://github.com/ditto-assistant/ditto-subnet/commit/ef554aa7d04b44766b7e6d7ad939a102720ba688))


## v0.149.0 (2026-08-30)

### Bug Fixes

- **dashboard**: Let a fleet deep link navigate away
  ([#1320](https://github.com/ditto-assistant/ditto-subnet/pull/1320),
  [`f473ae9`](https://github.com/ditto-assistant/ditto-subnet/commit/f473ae95410fe1a307d3bb86b30a53acbe0e6041))

- **model-relay**: Regenerate schema for authoring freezes
  ([#1324](https://github.com/ditto-assistant/ditto-subnet/pull/1324),
  [`493b5b5`](https://github.com/ditto-assistant/ditto-subnet/commit/493b5b5024937034650241fef13c5c11b19648ab))

- **scoring**: Classify recoverable generation errors
  ([#1319](https://github.com/ditto-assistant/ditto-subnet/pull/1319),
  [`206024d`](https://github.com/ditto-assistant/ditto-subnet/commit/206024df0ee12427cca4dbc78b57f4ad700a74be))

- **screener**: Accept Hetzner provider responses
  ([#1322](https://github.com/ditto-assistant/ditto-subnet/pull/1322),
  [`301d1a4`](https://github.com/ditto-assistant/ditto-subnet/commit/301d1a4207d111c30dc4dc6e456cd9db0150e4c1))

- **screener**: Heartbeat the effective rollback policy
  ([#1323](https://github.com/ditto-assistant/ditto-subnet/pull/1323),
  [`9336a39`](https://github.com/ditto-assistant/ditto-subnet/commit/9336a3986db313190667bea4c91e0ec420e125f8))

### Features

- **coding**: Add trusted shadow attempt runtime
  ([`21028fd`](https://github.com/ditto-assistant/ditto-subnet/commit/21028fd6572982e496f8a93f6e0e98478c62e595))

- **platform**: Deliver shadow coding authoring leases
  ([`1dc3391`](https://github.com/ditto-assistant/ditto-subnet/commit/1dc3391f71e6dd9a78dc7b50485f2c27c62645bf))

- **platform**: Deliver shadow coding grading leases
  ([`4eabfd1`](https://github.com/ditto-assistant/ditto-subnet/commit/4eabfd1cc61eae81c14fba5620c9fe76b8acbc1e))

- **platform**: Name the source-review stages for what they do
  ([#1325](https://github.com/ditto-assistant/ditto-subnet/pull/1325),
  [`0a2d18c`](https://github.com/ditto-assistant/ditto-subnet/commit/0a2d18cb28808ca041af180df2ab7dc57c31e3f4))

- **platform**: Persist shadow coding authoring freezes
  ([`1c5b027`](https://github.com/ditto-assistant/ditto-subnet/commit/1c5b027c02bea8434f50fed0349b54e697e6ce58))

- **validator**: Build shadow coding run evidence
  ([`98e0ed9`](https://github.com/ditto-assistant/ditto-subnet/commit/98e0ed9cc71b32bb0d6097fc00239ef47a00d71a))

- **validator**: Classify shadow coding failures
  ([`be8e8a1`](https://github.com/ditto-assistant/ditto-subnet/commit/be8e8a176e2b2b35aade76df1ed88d6903d690db))

- **validator**: Coordinate shadow coding attempts
  ([`cb57339`](https://github.com/ditto-assistant/ditto-subnet/commit/cb57339000fe5bd7657cbcfdf43a5b76cc7f9c77))

- **validator**: Submit shadow coding results
  ([`2a275ff`](https://github.com/ditto-assistant/ditto-subnet/commit/2a275ffdd7032930c605063c98f3d2098e31c9dd))


## v0.148.2 (2026-08-30)

### Bug Fixes

- **backroom**: Scope screening submissions to active bench
  ([#1321](https://github.com/ditto-assistant/ditto-subnet/pull/1321),
  [`a608b26`](https://github.com/ditto-assistant/ditto-subnet/commit/a608b265df5ff8df276956782ff9576d33d80e8c))


## v0.148.1 (2026-08-30)

### Bug Fixes

- **backroom**: Expose screener capacity writes through MCP
  ([#1318](https://github.com/ditto-assistant/ditto-subnet/pull/1318),
  [`6f0be1e`](https://github.com/ditto-assistant/ditto-subnet/commit/6f0be1e5652a5d91c58fb8ebb491de91cc960fc8))


## v0.148.0 (2026-08-30)

### Bug Fixes

- **screener**: Bound leases to real progress
  ([#1317](https://github.com/ditto-assistant/ditto-subnet/pull/1317),
  [`33967ef`](https://github.com/ditto-assistant/ditto-subnet/commit/33967efc670e6627a9a7a3404455df7ceeac1ff7))

### Features

- **coding**: Define artifact delivery contract
  ([`ab7efe5`](https://github.com/ditto-assistant/ditto-subnet/commit/ab7efe5b2f5a9b5ef71a371f0ac733b4a0592fe0))


## v0.147.1 (2026-08-30)

### Bug Fixes

- **screener**: Preserve preflight evidence through L4
  ([#1316](https://github.com/ditto-assistant/ditto-subnet/pull/1316),
  [`bf60b9b`](https://github.com/ditto-assistant/ditto-subnet/commit/bf60b9b36ffbf92e4d0b4a592b33f87a607aa5d5))


## v0.147.0 (2026-08-29)

### Features

- **coding**: Add verified artifact fetcher
  ([#1060](https://github.com/ditto-assistant/ditto-subnet/pull/1060),
  [`f7d55ab`](https://github.com/ditto-assistant/ditto-subnet/commit/f7d55ab7597eb43de9a21ad8ec0d6717aff2c6cd))


## v0.146.0 (2026-08-29)

### Features

- **screener**: Add exact full-review canary retry
  ([#1315](https://github.com/ditto-assistant/ditto-subnet/pull/1315),
  [`9f24282`](https://github.com/ditto-assistant/ditto-subnet/commit/9f2428225e9faf26cb3f36ee46d4b315cafe0b7e))


## v0.145.0 (2026-08-29)

### Bug Fixes

- **screener**: Bind review settings when claiming work
  ([#1314](https://github.com/ditto-assistant/ditto-subnet/pull/1314),
  [`9582fe0`](https://github.com/ditto-assistant/ditto-subnet/commit/9582fe0050668b66c31ce51229bd984866a6ec48))

### Features

- **screener**: Announce worker host specs on the heartbeat
  ([#1312](https://github.com/ditto-assistant/ditto-subnet/pull/1312),
  [`5dcd624`](https://github.com/ditto-assistant/ditto-subnet/commit/5dcd624ae72aca6c32b05c34cf8090b6cf7e3c19))


## v0.144.2 (2026-08-29)

### Bug Fixes

- **infra**: Keep screener updater in private state
  ([#1313](https://github.com/ditto-assistant/ditto-subnet/pull/1313),
  [`e6a5d16`](https://github.com/ditto-assistant/ditto-subnet/commit/e6a5d161b30a98187b170c0e2c7aedf98e901b2e))


## v0.144.1 (2026-08-29)

### Bug Fixes

- **infra**: Harden screener updater bootstrap
  ([#1310](https://github.com/ditto-assistant/ditto-subnet/pull/1310),
  [`5342b85`](https://github.com/ditto-assistant/ditto-subnet/commit/5342b854a1093b68409a9ff7f5e4929c0d97fd0f))


## v0.144.0 (2026-08-29)

### Bug Fixes

- **screener**: Honor rollback policy floor
  ([#1311](https://github.com/ditto-assistant/ditto-subnet/pull/1311),
  [`efeee63`](https://github.com/ditto-assistant/ditto-subnet/commit/efeee636e29355d1cffb88f86f4a48f994cff1bd))

### Features

- **platform**: Show the four source-review stages on admission cards
  ([#1305](https://github.com/ditto-assistant/ditto-subnet/pull/1305),
  [`870ad36`](https://github.com/ditto-assistant/ditto-subnet/commit/870ad3681c9e66aa5ad42e24acb21d5648dd2abd))


## v0.143.3 (2026-08-29)

### Bug Fixes

- **scoring**: Leave structured-output recovery to miners
  ([#1308](https://github.com/ditto-assistant/ditto-subnet/pull/1308),
  [`a1f5e9c`](https://github.com/ditto-assistant/ditto-subnet/commit/a1f5e9c88e6ed8adf1387058d7ad302edbbb3678))


## v0.143.2 (2026-08-29)

### Bug Fixes

- **screener**: Keep fleet builds local
  ([#1309](https://github.com/ditto-assistant/ditto-subnet/pull/1309),
  [`9bda54e`](https://github.com/ditto-assistant/ditto-subnet/commit/9bda54edd1a75e00e4e24cc2d95334b666618cd1))


## v0.143.1 (2026-08-29)

### Bug Fixes

- **platform**: Sanitize private provider traces
  ([#1307](https://github.com/ditto-assistant/ditto-subnet/pull/1307),
  [`8f9df33`](https://github.com/ditto-assistant/ditto-subnet/commit/8f9df33cfcddf333e2bdb4e343b4d19d07fe18bf))

### Documentation

- **validator**: Require non-root operator setup
  ([#1306](https://github.com/ditto-assistant/ditto-subnet/pull/1306),
  [`25337b2`](https://github.com/ditto-assistant/ditto-subnet/commit/25337b20a2010814575cce0719022b1ad8171991))


## v0.143.0 (2026-08-29)

### Bug Fixes

- **infra**: Install Docker CLI for screener updater
  ([#1302](https://github.com/ditto-assistant/ditto-subnet/pull/1302),
  [`4b770e9`](https://github.com/ditto-assistant/ditto-subnet/commit/4b770e9d98e944522dcf82655ecb8b7995aeb77f))

- **screener**: Finalize evidence-bearing reviews
  ([#1304](https://github.com/ditto-assistant/ditto-subnet/pull/1304),
  [`52ddb58`](https://github.com/ditto-assistant/ditto-subnet/commit/52ddb58836307f58286d116981182c2eeaed906c))

### Features

- **platform**: Build shadow coding task leases
  ([#1053](https://github.com/ditto-assistant/ditto-subnet/pull/1053),
  [`033ac1d`](https://github.com/ditto-assistant/ditto-subnet/commit/033ac1d0fc250551f8d6c7c78981adf2350e85a3))

- **platform**: Hydrate private coding task inputs
  ([#1051](https://github.com/ditto-assistant/ditto-subnet/pull/1051),
  [`2798ba0`](https://github.com/ditto-assistant/ditto-subnet/commit/2798ba0dabb0bb74b862eed2e154ba871b98ec1f))

- **platform**: Mint shadow coding artifact capabilities
  ([#1055](https://github.com/ditto-assistant/ditto-subnet/pull/1055),
  [`cfbe744`](https://github.com/ditto-assistant/ditto-subnet/commit/cfbe744f25a650204c438a9767d820c0da39f34f))


## v0.142.0 (2026-08-29)

### Features

- **platform**: Issue shadow coding ticket sets
  ([#1050](https://github.com/ditto-assistant/ditto-subnet/pull/1050),
  [`81729aa`](https://github.com/ditto-assistant/ditto-subnet/commit/81729aa1fd439263c48e7138e652fff5af392156))


## v0.141.1 (2026-08-29)

### Bug Fixes

- **ci**: Tolerate postgres initdb handoff
  ([#1303](https://github.com/ditto-assistant/ditto-subnet/pull/1303),
  [`37d3b58`](https://github.com/ditto-assistant/ditto-subnet/commit/37d3b58b4342cc3adf7fe202c6c9dad364cbc294))


## v0.141.0 (2026-08-29)

### Bug Fixes

- **miner**: Keep starter database on writable tmpfs
  ([#1298](https://github.com/ditto-assistant/ditto-subnet/pull/1298),
  [`f49ee49`](https://github.com/ditto-assistant/ditto-subnet/commit/f49ee49914f5d2171ed0972aa8b51b2bfd23ffa7))

- **platform**: Restore scored screener snapshots
  ([#1301](https://github.com/ditto-assistant/ditto-subnet/pull/1301),
  [`7929ed8`](https://github.com/ditto-assistant/ditto-subnet/commit/7929ed822f73b6f10c1d5cb95edf70e778612967))

- **screener**: Harden disposable fleet guests
  ([#1299](https://github.com/ditto-assistant/ditto-subnet/pull/1299),
  [`3b989df`](https://github.com/ditto-assistant/ditto-subnet/commit/3b989df2d1673bf5425a06d0c5b3bb9577e55ee8))

### Features

- **platform**: Reconcile shadow coding runs
  ([`2041a77`](https://github.com/ditto-assistant/ditto-subnet/commit/2041a7732f04d56b190d94d39b34909af069eea7))


## v0.140.0 (2026-08-29)

### Features

- **platform**: Load private coding catalog records
  ([`d19ffb8`](https://github.com/ditto-assistant/ditto-subnet/commit/d19ffb81888ad5d43648e80f1f5cd7341ea30cf4))


## v0.139.1 (2026-08-29)

### Bug Fixes

- **platform**: Allow incident policy rollback to floor
  ([#1296](https://github.com/ditto-assistant/ditto-subnet/pull/1296),
  [`a8d3cfc`](https://github.com/ditto-assistant/ditto-subnet/commit/a8d3cfc3470a6b0a7c8a54422a565db2aa70286a))


## v0.139.0 (2026-08-29)

### Bug Fixes

- **infra**: Bootstrap screener X.509 pool admin
  ([#1294](https://github.com/ditto-assistant/ditto-subnet/pull/1294),
  [`574c56b`](https://github.com/ditto-assistant/ditto-subnet/commit/574c56b4fac46f8cfd47376eeafeb0de385dba53))

- **screener**: Route adjudicator completion limit
  ([#1295](https://github.com/ditto-assistant/ditto-subnet/pull/1295),
  [`23ea772`](https://github.com/ditto-assistant/ditto-subnet/commit/23ea7722f1a1517e6bec711fce6a719bedcef69f))

### Features

- **platform**: Issue finalized shadow coding runs
  ([`67f5da5`](https://github.com/ditto-assistant/ditto-subnet/commit/67f5da5bcf9953367a4385fba4233dc6e93f72d3))


## v0.138.0 (2026-08-29)

### Features

- **platform**: Persist shadow coding selection assignments
  ([`a9fad22`](https://github.com/ditto-assistant/ditto-subnet/commit/a9fad22d6a2745f43a17272427d09c906f79261f))


## v0.137.0 (2026-08-29)

### Bug Fixes

- **screener**: Correct invalid review submissions in trajectory
  ([#1293](https://github.com/ditto-assistant/ditto-subnet/pull/1293),
  [`2dfd7b4`](https://github.com/ditto-assistant/ditto-subnet/commit/2dfd7b464ec928074449b634426542118ae61a36))

### Features

- Report validator updater self-refresh status
  ([#1290](https://github.com/ditto-assistant/ditto-subnet/pull/1290),
  [`33ec683`](https://github.com/ditto-assistant/ditto-subnet/commit/33ec68357457c50c1be26a46b362ac7616ea740b))

- **coding**: Add shadow private catalog selector
  ([`41452c4`](https://github.com/ditto-assistant/ditto-subnet/commit/41452c48d947552280d748836ca3f23efae18954))

- **infra**: Add exact-subject screener X.509 identity
  ([#1291](https://github.com/ditto-assistant/ditto-subnet/pull/1291),
  [`86f569d`](https://github.com/ditto-assistant/ditto-subnet/commit/86f569dbdf93b8ee54ab5a6995722a474930fedd))

- **platform**: Add signed coding catalog exposure ledger
  ([`51f6802`](https://github.com/ditto-assistant/ditto-subnet/commit/51f68026ca27bfc1b840ead28d1b80bac849fb36))

- **screener**: Add authenticated pull fleet updates
  ([#1288](https://github.com/ditto-assistant/ditto-subnet/pull/1288),
  [`02035a3`](https://github.com/ditto-assistant/ditto-subnet/commit/02035a3730175c54267029ee4698aa4bb586d057))


## v0.136.1 (2026-08-29)

### Bug Fixes

- **screener**: Let models correct bounded analyzer results
  ([#1289](https://github.com/ditto-assistant/ditto-subnet/pull/1289),
  [`f81ac72`](https://github.com/ditto-assistant/ditto-subnet/commit/f81ac727b83a04047ca874ff358a2ba0652ee27e))


## v0.136.0 (2026-08-29)

### Bug Fixes

- **infra**: Use supported IAP IAM for rehearsal host
  ([#1286](https://github.com/ditto-assistant/ditto-subnet/pull/1286),
  [`f52a313`](https://github.com/ditto-assistant/ditto-subnet/commit/f52a313b2d1115135e8b3043dfb6e6973bfb2e64))

### Features

- **platform**: Add audited screener bootstrap grants
  ([#1287](https://github.com/ditto-assistant/ditto-subnet/pull/1287),
  [`ffe729e`](https://github.com/ditto-assistant/ditto-subnet/commit/ffe729ec1566f10764d6e9031e46d39f4c1dd953))


## v0.135.0 (2026-08-29)

### Features

- **platform**: Add separate shadow coding evaluation ledger
  ([`893dcd5`](https://github.com/ditto-assistant/ditto-subnet/commit/893dcd5d4b70eac4ffb9f8971345b4775271ea55))


## v0.134.0 (2026-08-29)

### Bug Fixes

- **screener**: Preserve rootless Docker endpoint
  ([#1285](https://github.com/ditto-assistant/ditto-subnet/pull/1285),
  [`9ffad16`](https://github.com/ditto-assistant/ditto-subnet/commit/9ffad1631eae4f315211a6e70bd2158b7798d002))

### Features

- **platform**: Add shadow core qualification hysteresis
  ([`547658f`](https://github.com/ditto-assistant/ditto-subnet/commit/547658fba8d5de785610ce7a44c25937b143b7c1))


## v0.133.1 (2026-08-29)

### Bug Fixes

- **screener**: Share source with rootless analyzer
  ([#1284](https://github.com/ditto-assistant/ditto-subnet/pull/1284),
  [`05df229`](https://github.com/ditto-assistant/ditto-subnet/commit/05df229dfb59bcf97a39fa9a630e27b67ecc9a80))

### Performance Improvements

- **screener**: Reuse images for policy rescreens
  ([#1283](https://github.com/ditto-assistant/ditto-subnet/pull/1283),
  [`d7e5eb9`](https://github.com/ditto-assistant/ditto-subnet/commit/d7e5eb9e8427845c5bb7d71c72bc5fe0a19c178b))


## v0.133.0 (2026-08-29)

### Features

- **screener**: Add node-scoped channel leases
  ([#1270](https://github.com/ditto-assistant/ditto-subnet/pull/1270),
  [`b61450e`](https://github.com/ditto-assistant/ditto-subnet/commit/b61450e55ba4eed34468d641b8a7be89d5ffaf81))

- **screener**: Restore dedicated fleet with GCE overflow
  ([#1271](https://github.com/ditto-assistant/ditto-subnet/pull/1271),
  [`3400174`](https://github.com/ditto-assistant/ditto-subnet/commit/34001748a6cbcb1e9e0a3da15d5cc9dba2697bda))


## v0.132.0 (2026-08-29)

### Bug Fixes

- **screener**: Autoheal unavailable executors
  ([#1282](https://github.com/ditto-assistant/ditto-subnet/pull/1282),
  [`626615b`](https://github.com/ditto-assistant/ditto-subnet/commit/626615b957ee4db95ad936979450ccc8875cbffd))

### Features

- **platform**: Persist shadow coding certifications
  ([`b4101e7`](https://github.com/ditto-assistant/ditto-subnet/commit/b4101e748fb701741da69a1d6604b304472944c1))


## v0.131.1 (2026-08-29)

### Bug Fixes

- **screener**: Keep GCE-first work on fleet
  ([#1277](https://github.com/ditto-assistant/ditto-subnet/pull/1277),
  [`bc7e324`](https://github.com/ditto-assistant/ditto-subnet/commit/bc7e324e5aa6e1f0c3de5b9896c39af257eb6613))


## v0.131.0 (2026-08-29)

### Features

- **coding**: Add shadow capability certification
  ([`a658f7a`](https://github.com/ditto-assistant/ditto-subnet/commit/a658f7afc99f680704e406a08fe8224265facee5))


## v0.130.0 (2026-08-29)

### Features

- **coding**: Add shadow sandbox executor
  ([`c51b6fe`](https://github.com/ditto-assistant/ditto-subnet/commit/c51b6fee10c0aef9faafd4e0775ec78518e55ff6))


## v0.129.0 (2026-08-29)

### Features

- **coding**: Add shadow pristine grader
  ([`0e18a8c`](https://github.com/ditto-assistant/ditto-subnet/commit/0e18a8c731af2d2aa33fc19a618eb05f99f547cf))


## v0.128.0 (2026-08-29)

### Features

- **coding**: Add shadow coding-runner freezer
  ([`090e23d`](https://github.com/ditto-assistant/ditto-subnet/commit/090e23deec0778a9be920b9f8b295738090376c4))

- **coding**: Add shadow evidence contracts
  ([`b2f44fe`](https://github.com/ditto-assistant/ditto-subnet/commit/b2f44fe0f130ce2b63e9826f1f6775ac4bf1f168))


## v0.127.0 (2026-08-29)

### Features

- **coding**: Add reference coding-agent starter
  ([#985](https://github.com/ditto-assistant/ditto-subnet/pull/985),
  [`eda3c1a`](https://github.com/ditto-assistant/ditto-subnet/commit/eda3c1ae34d86510b6cc726819a498d70a29e924))


## v0.126.1 (2026-08-29)

### Bug Fixes

- **screener**: Allow private Cloud Run failure logs
  ([#1272](https://github.com/ditto-assistant/ditto-subnet/pull/1272),
  [`2ec6528`](https://github.com/ditto-assistant/ditto-subnet/commit/2ec6528fa42b468508fd30bb08a3a68659155ed5))

- **screener**: Prefer nonblocking GCP screening lanes
  ([#1275](https://github.com/ditto-assistant/ditto-subnet/pull/1275),
  [`e7ad2a5`](https://github.com/ditto-assistant/ditto-subnet/commit/e7ad2a5b06c81441bc7e0835c07ad57a3abeb420))


## v0.126.0 (2026-08-29)

### Features

- **dashboard**: Segment admission progress and separate queued work
  ([#1273](https://github.com/ditto-assistant/ditto-subnet/pull/1273),
  [`4675211`](https://github.com/ditto-assistant/ditto-subnet/commit/467521134a2e27c6ca4cad9efed71b0275e8a4c6))


## v0.125.0 (2026-08-29)

### Documentation

- **skill**: Add bounded screener worker logs
  ([#1269](https://github.com/ditto-assistant/ditto-subnet/pull/1269),
  [`96e4ad8`](https://github.com/ditto-assistant/ditto-subnet/commit/96e4ad806dc2ca9f602d3d3d25363574b2beb4ef))

### Features

- **screener**: Policy v11 with scheduled activation
  ([#1245](https://github.com/ditto-assistant/ditto-subnet/pull/1245),
  [`9b132f4`](https://github.com/ditto-assistant/ditto-subnet/commit/9b132f4e975207a99c0cb8a8d025179e2b01b10f))


## v0.124.3 (2026-08-29)

### Bug Fixes

- **screener**: Keep GCE workers for Targon-first routing
  ([#1267](https://github.com/ditto-assistant/ditto-subnet/pull/1267),
  [`67e4080`](https://github.com/ditto-assistant/ditto-subnet/commit/67e40806f01e0b0bd3d8689763e4a4e32dd1b41d))

### Chores

- **screener**: Format fallback regression test
  ([#1268](https://github.com/ditto-assistant/ditto-subnet/pull/1268),
  [`03fa2e9`](https://github.com/ditto-assistant/ditto-subnet/commit/03fa2e91ec88bd9dd4f6acee22274113e05e8406))


## v0.124.2 (2026-08-29)

### Bug Fixes

- **screener**: Restore fallback and renew leases
  ([#1266](https://github.com/ditto-assistant/ditto-subnet/pull/1266),
  [`40d338a`](https://github.com/ditto-assistant/ditto-subnet/commit/40d338ab5db983c9fd904338d43b0a6e36cb1fc4))


## v0.124.1 (2026-08-29)

### Bug Fixes

- Expose parked and stuck admission queue states
  ([#1264](https://github.com/ditto-assistant/ditto-subnet/pull/1264),
  [`184a233`](https://github.com/ditto-assistant/ditto-subnet/commit/184a23335e8168a00ce4e19389621d774282a897))

### Performance Improvements

- **mine**: Cache starter-kit rust dependencies
  ([#1265](https://github.com/ditto-assistant/ditto-subnet/pull/1265),
  [`5a31fd1`](https://github.com/ditto-assistant/ditto-subnet/commit/5a31fd18a6b317fef9b38d3601aedb2e040b6d15))


## v0.124.0 (2026-08-29)

### Bug Fixes

- Require manual retries for cost-bearing work
  ([#1201](https://github.com/ditto-assistant/ditto-subnet/pull/1201),
  [`6fec2ba`](https://github.com/ditto-assistant/ditto-subnet/commit/6fec2badb810108150bdd922e9303ed909fda0cb))

- **platform**: Harden screening failure handling
  ([#1260](https://github.com/ditto-assistant/ditto-subnet/pull/1260),
  [`e096e09`](https://github.com/ditto-assistant/ditto-subnet/commit/e096e09453c000bcd8c628f81a3d6b2c6e9411a4))

- **platform**: Park work during provider outages
  ([#1226](https://github.com/ditto-assistant/ditto-subnet/pull/1226),
  [`bc07ac1`](https://github.com/ditto-assistant/ditto-subnet/commit/bc07ac17a2de1fa377d2429198d6af11fd1e776b))

### Documentation

- **coding**: Define private execution protocol
  ([`3f86008`](https://github.com/ditto-assistant/ditto-subnet/commit/3f8600893e5d7ff5e2eacefc3afe9b3ff7c3b39e))

### Features

- **coding**: Add typed public practice runtime
  ([`b942ddc`](https://github.com/ditto-assistant/ditto-subnet/commit/b942ddc3ecec2aaf60f915671230fef4515b2853))


## v0.123.0 (2026-08-29)

### Bug Fixes

- **infra**: Allow restricted iam preflight
  ([#1258](https://github.com/ditto-assistant/ditto-subnet/pull/1258),
  [`bfd4c53`](https://github.com/ditto-assistant/ditto-subnet/commit/bfd4c53fefcc80613992a598701462e80e08c7b3))

- **infra**: Make hotkey bootstrap requirements readable
  ([#1257](https://github.com/ditto-assistant/ditto-subnet/pull/1257),
  [`dcdead8`](https://github.com/ditto-assistant/ditto-subnet/commit/dcdead898858510314eb734c0d4497913310cf3f))

- **infra**: Run pinned hotkey generator directly
  ([#1259](https://github.com/ditto-assistant/ditto-subnet/pull/1259),
  [`1519155`](https://github.com/ditto-assistant/ditto-subnet/commit/151915569b1aef7c51540e444bafade210eceb7b))

### Features

- **coding**: Add shadow coding-datagen foundation
  ([`b186ab5`](https://github.com/ditto-assistant/ditto-subnet/commit/b186ab5903dcceb2df72cbf0dd6dc0a8276e5893))


## v0.122.0 (2026-08-28)

### Bug Fixes

- **screener**: Make the gradient hold threshold mean something
  ([#1250](https://github.com/ditto-assistant/ditto-subnet/pull/1250),
  [`ab87291`](https://github.com/ditto-assistant/ditto-subnet/commit/ab8729122df17e69490b91c01123c3b62e22b08a))

### Features

- **infra**: Grant Brian local OpenRouter key access
  ([#1256](https://github.com/ditto-assistant/ditto-subnet/pull/1256),
  [`d8a6d6e`](https://github.com/ditto-assistant/ditto-subnet/commit/d8a6d6e6efa0e5429202102c2742894184723e83))

- **platform**: Terminalize adjudicated source reviews
  ([#1252](https://github.com/ditto-assistant/ditto-subnet/pull/1252),
  [`617634f`](https://github.com/ditto-assistant/ditto-subnet/commit/617634f597ef6f98f0c7c02f7c3c69d29ddb8f5b))

- **screener**: Adjudicate held source reviews instead of queuing them
  ([#1251](https://github.com/ditto-assistant/ditto-subnet/pull/1251),
  [`927c2d7`](https://github.com/ditto-assistant/ditto-subnet/commit/927c2d712b5043988c82f7ffd1b38accde42b4e1))


## v0.121.4 (2026-08-28)

### Bug Fixes

- **validator**: Accept legacy Bittensor hotkeys in Pylon
  ([#1255](https://github.com/ditto-assistant/ditto-subnet/pull/1255),
  [`b7de21a`](https://github.com/ditto-assistant/ditto-subnet/commit/b7de21ac0d237e8e817fb979ada552eed701a1c6))

- **validator**: Verify hotkey checkout as repository owner
  ([#1254](https://github.com/ditto-assistant/ditto-subnet/pull/1254),
  [`320a014`](https://github.com/ditto-assistant/ditto-subnet/commit/320a0141a4f305de41ddcd323592bac586d7c14d))


## v0.121.3 (2026-08-28)

### Bug Fixes

- **screener**: Prevent truncated and orphaned source reviews
  ([#1248](https://github.com/ditto-assistant/ditto-subnet/pull/1248),
  [`4f1113f`](https://github.com/ditto-assistant/ditto-subnet/commit/4f1113f6679dc3aab512dcfe7c024fb098c77007))


## v0.121.2 (2026-08-28)

### Bug Fixes

- **screener**: Calibrate source-review court safe harbors
  ([#1225](https://github.com/ditto-assistant/ditto-subnet/pull/1225),
  [`815324c`](https://github.com/ditto-assistant/ditto-subnet/commit/815324c892be24841082a601d7fb33b2a47b538a))

- **validator**: Avoid IAP bootstrap policy deadlock
  ([#1246](https://github.com/ditto-assistant/ditto-subnet/pull/1246),
  [`6d212ff`](https://github.com/ditto-assistant/ditto-subnet/commit/6d212fff32f4e2a29ef8556470791ec1a9fd22b7))

- **validator**: Honor protected hotkey admin phases
  ([#1247](https://github.com/ditto-assistant/ditto-subnet/pull/1247),
  [`83a3d83`](https://github.com/ditto-assistant/ditto-subnet/commit/83a3d8317305c3c710dfa618def46420c7ae30f2))

- **validator**: Wire production W&B secret
  ([#1244](https://github.com/ditto-assistant/ditto-subnet/pull/1244),
  [`7fa15cc`](https://github.com/ditto-assistant/ditto-subnet/commit/7fa15ccec3130b50d6b6c239763e5389fc37905e))


## v0.121.1 (2026-08-28)

### Performance Improvements

- **platform**: Launch source review alongside build and smoke
  ([#1237](https://github.com/ditto-assistant/ditto-subnet/pull/1237),
  [`84d7b81`](https://github.com/ditto-assistant/ditto-subnet/commit/84d7b81a3fc18f17c43032d2bd358c97ffe73e3c))

- **platform**: Reuse verified screening results across attempts
  ([#1238](https://github.com/ditto-assistant/ditto-subnet/pull/1238),
  [`ee1dd3c`](https://github.com/ditto-assistant/ditto-subnet/commit/ee1dd3ca90b88233772552c23f6d7553497240ec))

- **screener**: Bound and accelerate L1 source review
  ([#1239](https://github.com/ditto-assistant/ditto-subnet/pull/1239),
  [`5b4294b`](https://github.com/ditto-assistant/ditto-subnet/commit/5b4294ba125a0131e096a3aff541f0c513348197))


## v0.121.0 (2026-08-28)

### Features

- **validator**: Enable secure GCP production bootstrap
  ([#1189](https://github.com/ditto-assistant/ditto-subnet/pull/1189),
  [`b83e9ad`](https://github.com/ditto-assistant/ditto-subnet/commit/b83e9ad1a43bd235136fd70b6e6e5b5408af0c52))


## v0.120.1 (2026-08-28)

### Bug Fixes

- **validator**: Reject unwritable updater checkouts
  ([#1230](https://github.com/ditto-assistant/ditto-subnet/pull/1230),
  [`9dffc32`](https://github.com/ditto-assistant/ditto-subnet/commit/9dffc327851d6fac0cc9edb37d93d8571ffc3e8e))


## v0.120.0 (2026-08-28)

### Features

- **screener**: Fail enforced planner-model tool plans under I7
  ([#1231](https://github.com/ditto-assistant/ditto-subnet/pull/1231),
  [`85aea76`](https://github.com/ditto-assistant/ditto-subnet/commit/85aea76c63372e47f2d076ea71719884c48cf926))


## v0.119.0 (2026-08-28)

### Features

- **backroom**: Add audited hotkey unban control
  ([#1229](https://github.com/ditto-assistant/ditto-subnet/pull/1229),
  [`25035bd`](https://github.com/ditto-assistant/ditto-subnet/commit/25035bd58dee98851828a69b03bf275b92561bec))

- **screener**: Structured review-notes ledger with gradient verdicts and bigger budgets
  ([#1228](https://github.com/ditto-assistant/ditto-subnet/pull/1228),
  [`81f0a01`](https://github.com/ditto-assistant/ditto-subnet/commit/81f0a018b552a59813bf6922519456c00ee86d6f))


## v0.118.0 (2026-08-28)

### Bug Fixes

- **validator**: Recover pylon and refresh the updater
  ([#1196](https://github.com/ditto-assistant/ditto-subnet/pull/1196),
  [`b314a92`](https://github.com/ditto-assistant/ditto-subnet/commit/b314a9257d1bbce7c5085110477892b0b189316f))

### Documentation

- **backroom-review**: Add finding-backed hold adjudication doctrine
  ([#1222](https://github.com/ditto-assistant/ditto-subnet/pull/1222),
  [`0932de9`](https://github.com/ditto-assistant/ditto-subnet/commit/0932de9022b4af3b8b6fdb2f3bad5dd193808827))

- **skills**: Resolve relay logs from the live release tree in read_platform_logs.sh
  ([#1220](https://github.com/ditto-assistant/ditto-subnet/pull/1220),
  [`2386051`](https://github.com/ditto-assistant/ditto-subnet/commit/2386051fea24f6cb9e98a749ac5dea91ae8f703f))

### Features

- **platform**: Expose honest admission-retry state on the public pipeline
  ([#1221](https://github.com/ditto-assistant/ditto-subnet/pull/1221),
  [`c45d182`](https://github.com/ditto-assistant/ditto-subnet/commit/c45d182417b2f46c7f116e6d87358aa927e41e6b))


## v0.117.5 (2026-08-28)

### Bug Fixes

- **platform**: Back off failed screening attempts from failure time, not lease end
  ([#1218](https://github.com/ditto-assistant/ditto-subnet/pull/1218),
  [`e9c5db1`](https://github.com/ditto-assistant/ditto-subnet/commit/e9c5db102a3ee1be3abc9de5467f3d8c8abbdc35))

- **screener**: Ride the long unbilled ladder for HTTP faults and non-JSON bodies
  ([#1219](https://github.com/ditto-assistant/ditto-subnet/pull/1219),
  [`57cdf96`](https://github.com/ditto-assistant/ditto-subnet/commit/57cdf967c16efd698539cb2d45a5df112b1f74fb))


## v0.117.4 (2026-08-28)

### Bug Fixes

- **screener**: Retry unclassified model-body faults on the transport ladder
  ([#1214](https://github.com/ditto-assistant/ditto-subnet/pull/1214),
  [`25ef293`](https://github.com/ditto-assistant/ditto-subnet/commit/25ef293225fe8b75fd5f92a78579a73c28352787))


## v0.117.3 (2026-08-28)

### Bug Fixes

- **platform**: Carry Targon refusal bodies into TargonAPIError reasons
  ([#1213](https://github.com/ditto-assistant/ditto-subnet/pull/1213),
  [`2bf4c0e`](https://github.com/ditto-assistant/ditto-subnet/commit/2bf4c0e79499698c8067702b7e6ed560875ea519))

### Documentation

- **skills**: Route live log diagnosis to pm2 and Cloud Run log surfaces
  ([#1212](https://github.com/ditto-assistant/ditto-subnet/pull/1212),
  [`0dd8143`](https://github.com/ditto-assistant/ditto-subnet/commit/0dd8143b290cb5653f1124665f495f931b656c91))


## v0.117.2 (2026-08-28)

### Bug Fixes

- **screener-orchestrator**: Pull Kaniko base images through mirror.gcr.io
  ([#1211](https://github.com/ditto-assistant/ditto-subnet/pull/1211),
  [`9fd45ea`](https://github.com/ditto-assistant/ditto-subnet/commit/9fd45eaa69f623147aae944ecc7e60801e3dd4fe))


## v0.117.1 (2026-08-28)

### Bug Fixes

- **platform**: Persist platform-attested quarantine audits without 500
  ([#1209](https://github.com/ditto-assistant/ditto-subnet/pull/1209),
  [`93e7702`](https://github.com/ditto-assistant/ditto-subnet/commit/93e7702f62138b47d49691566ef4cc4c000a56f0))

- **screener**: Retry model faults relayed inside HTTP 200 review bodies
  ([#1210](https://github.com/ditto-assistant/ditto-subnet/pull/1210),
  [`a2526bb`](https://github.com/ditto-assistant/ditto-subnet/commit/a2526bb6942bda30869504fc7e30064a8430fb10))


## v0.117.0 (2026-08-28)

### Features

- **backroom**: Compact get_miner_owner_footprint payloads
  ([#1200](https://github.com/ditto-assistant/ditto-subnet/pull/1200),
  [`e7b52ef`](https://github.com/ditto-assistant/ditto-subnet/commit/e7b52ef2401aa0339fa38b45f7b5720cc1e0719a))


## v0.116.1 (2026-08-28)

### Bug Fixes

- **platform**: Keep fleet rows and review holds across operations polls
  ([#1198](https://github.com/ditto-assistant/ditto-subnet/pull/1198),
  [`c6408e8`](https://github.com/ditto-assistant/ditto-subnet/commit/c6408e856afa852ebd8a0701e4a392efb43efd2a))


## v0.116.0 (2026-08-28)

### Bug Fixes

- **infra**: Drop deleted Google identities from ssh_users
  ([#1199](https://github.com/ditto-assistant/ditto-subnet/pull/1199),
  [`ef68b35`](https://github.com/ditto-assistant/ditto-subnet/commit/ef68b3560580197a513376678a0f4e220e507bdb))

### Chores

- Agent/ath v10 independent pass
  ([#1197](https://github.com/ditto-assistant/ditto-subnet/pull/1197),
  [`f683e4f`](https://github.com/ditto-assistant/ditto-subnet/commit/f683e4ff20fb97f92e60b318a2924bd056ca4397))

### Features

- **preview**: Publish guarded dashboard URLs
  ([#1088](https://github.com/ditto-assistant/ditto-subnet/pull/1088),
  [`678234c`](https://github.com/ditto-assistant/ditto-subnet/commit/678234ce19d3c0fa1b59d6687a6428235f319236))


## v0.115.3 (2026-08-27)

### Bug Fixes

- **platform**: Honor retryable_infra source-review dispositions
  ([#1191](https://github.com/ditto-assistant/ditto-subnet/pull/1191),
  [`66443bb`](https://github.com/ditto-assistant/ditto-subnet/commit/66443bb4def2b95718b9dc97029f42c32f69f425))

- **screener**: Recover provider error bodies and toolless model turns
  ([#1192](https://github.com/ditto-assistant/ditto-subnet/pull/1192),
  [`01b00ac`](https://github.com/ditto-assistant/ditto-subnet/commit/01b00ac1cc66eb7d9ce626cde1bae52291501a11))

- **validator**: Keep canonical slots polling during retests
  ([#1195](https://github.com/ditto-assistant/ditto-subnet/pull/1195),
  [`afd3120`](https://github.com/ditto-assistant/ditto-subnet/commit/afd31205233948e6e6712e0e8518948ef322692d))


## v0.115.2 (2026-08-27)

### Bug Fixes

- **platform**: Keep the pipeline lanes' scroll containers alive across polls
  ([#1194](https://github.com/ditto-assistant/ditto-subnet/pull/1194),
  [`3bb122c`](https://github.com/ditto-assistant/ditto-subnet/commit/3bb122cc9624ef52fbf8e6523082d7bff5e44407))

- **platform**: Require manual confirmation retries
  ([#1193](https://github.com/ditto-assistant/ditto-subnet/pull/1193),
  [`9533e0a`](https://github.com/ditto-assistant/ditto-subnet/commit/9533e0af10485f40852114ffd0c90af3cd689b80))


## v0.115.1 (2026-08-27)

### Bug Fixes

- **platform**: Preserve dashboard scroll and row identity
  ([`aa47df6`](https://github.com/ditto-assistant/ditto-subnet/commit/aa47df669cfd2c71312cca59fefbbe5898beba4a))

### Refactoring

- **platform**: Render lists through For/Index, not .map
  ([`8c3bf91`](https://github.com/ditto-assistant/ditto-subnet/commit/8c3bf91a695d5acdc0ba0a306500fd1efa29d28a))


## v0.115.0 (2026-08-27)

### Features

- **backroom**: Control screener policy manifests
  ([#1188](https://github.com/ditto-assistant/ditto-subnet/pull/1188),
  [`64a8994`](https://github.com/ditto-assistant/ditto-subnet/commit/64a8994df8284b94a47dad1d4d0b8d49b26bb745))


## v0.114.1 (2026-08-27)

### Bug Fixes

- **platform**: Bound policy-bump rescreens to the active benchmark era
  ([#1187](https://github.com/ditto-assistant/ditto-subnet/pull/1187),
  [`be209fb`](https://github.com/ditto-assistant/ditto-subnet/commit/be209fb5e04b3f7f50b4dfc398ac55fb82a423e0))


## v0.114.0 (2026-08-27)

### Bug Fixes

- **infra**: Size platform app boot disks to 100G
  ([#1185](https://github.com/ditto-assistant/ditto-subnet/pull/1185),
  [`f1a986c`](https://github.com/ditto-assistant/ditto-subnet/commit/f1a986c7a3bddcc726d532f6e14eeac862b4dc0e))

### Documentation

- **backroom-review**: Pin renamed-compiler ATH holdings
  ([#1184](https://github.com/ditto-assistant/ditto-subnet/pull/1184),
  [`4bfb2dd`](https://github.com/ditto-assistant/ditto-subnet/commit/4bfb2ddd4ff73d32e8815b930fac81a3ad7d172f))

### Features

- **screener**: Enforce policy v10 invariants
  ([#1186](https://github.com/ditto-assistant/ditto-subnet/pull/1186),
  [`26b3fe2`](https://github.com/ditto-assistant/ditto-subnet/commit/26b3fe2e58c00a26b271da23e50b9823d8cef38c))


## v0.113.4 (2026-08-27)

### Bug Fixes

- **platform**: Retry runtime smoke without rebuilding kaniko
  ([#1181](https://github.com/ditto-assistant/ditto-subnet/pull/1181),
  [`70d9225`](https://github.com/ditto-assistant/ditto-subnet/commit/70d92256d711b8d910c3bb783cf9d4c94a2d0f2d))


## v0.113.3 (2026-08-27)

### Bug Fixes

- **inference**: Stop token-wall retries and allow a 150M cap
  ([#1180](https://github.com/ditto-assistant/ditto-subnet/pull/1180),
  [`52f6e85`](https://github.com/ditto-assistant/ditto-subnet/commit/52f6e852f2ecadf268dbbc4ed791a8d6b69bf4f1))


## v0.113.2 (2026-08-27)

### Bug Fixes

- **platform**: Park repeated provider-backoff screening failures with peer evidence
  ([#1183](https://github.com/ditto-assistant/ditto-subnet/pull/1183),
  [`c87ab8b`](https://github.com/ditto-assistant/ditto-subnet/commit/c87ab8bf14c48906929b3e388b6385a8eea95079))


## v0.113.1 (2026-08-27)

### Bug Fixes

- **screener**: Catch worksheet-fallback overwrite and scored-family decline gates
  ([#1182](https://github.com/ditto-assistant/ditto-subnet/pull/1182),
  [`72445d9`](https://github.com/ditto-assistant/ditto-subnet/commit/72445d939db25fd7665cabe66289f0f09fd61bba))

### Chores

- **agents**: Tighten context lookup routing
  ([#1175](https://github.com/ditto-assistant/ditto-subnet/pull/1175),
  [`33e3142`](https://github.com/ditto-assistant/ditto-subnet/commit/33e3142ada02c30d7ececd921760c1e3dd86c588))

- **tests**: Wrap confirmation-transport bind-failure signature
  ([#1178](https://github.com/ditto-assistant/ditto-subnet/pull/1178),
  [`099f32f`](https://github.com/ditto-assistant/ditto-subnet/commit/099f32f2dad51678d8afcfe0c8c6904ac9c77441))


## v0.113.0 (2026-08-26)

### Bug Fixes

- **dittobench**: Distinguish confirmation tool_endpoint bind failures
  ([#1171](https://github.com/ditto-assistant/ditto-subnet/pull/1171),
  [`ca09cfe`](https://github.com/ditto-assistant/ditto-subnet/commit/ca09cfee7de90b99258522822d72a357711f1a69))

- **platform**: Pin Cloud Run after Targon provision deaths
  ([#1170](https://github.com/ditto-assistant/ditto-subnet/pull/1170),
  [`635ebad`](https://github.com/ditto-assistant/ditto-subnet/commit/635ebaddab577200c363d2bd10f594c42635bfaa))

- **platform**: Raise confirmation dollar ceiling to $2000
  ([#1177](https://github.com/ditto-assistant/ditto-subnet/pull/1177),
  [`0aca476`](https://github.com/ditto-assistant/ditto-subnet/commit/0aca476787624be76f06552c2b012f3f0e72e351))

### Chores

- **tests**: Wrap v9 confirmation transport test signature
  ([#1179](https://github.com/ditto-assistant/ditto-subnet/pull/1179),
  [`99ccc64`](https://github.com/ditto-assistant/ditto-subnet/commit/99ccc64cd934eb98ceded6c298a6b2035f98bef1))

### Features

- Add Backroom reject for running screening submissions
  ([#1172](https://github.com/ditto-assistant/ditto-subnet/pull/1172),
  [`f6a3e23`](https://github.com/ditto-assistant/ditto-subnet/commit/f6a3e2330803ccb836bc33f694a6523aaaac408d))

- **infra**: Add brian@omniaura.ai to platform ssh_users
  ([#1174](https://github.com/ditto-assistant/ditto-subnet/pull/1174),
  [`ae832cc`](https://github.com/ditto-assistant/ditto-subnet/commit/ae832cc87ed834c2210c66b0f042fc467a35af41))

- **infra**: Grant debug operators unconditioned compute.viewer
  ([#1173](https://github.com/ditto-assistant/ditto-subnet/pull/1173),
  [`9f43e07`](https://github.com/ditto-assistant/ditto-subnet/commit/9f43e07a3f2e31cedfe3cc9e834d8cfc7c0617f3))

- **infra**: Grant ssh_users actAs on platform API SA
  ([#1176](https://github.com/ditto-assistant/ditto-subnet/pull/1176),
  [`dc7fcd9`](https://github.com/ditto-assistant/ditto-subnet/commit/dc7fcd9a875ae8a4ecb70c354720ccfe2ab02387))


## v0.112.2 (2026-08-26)

### Bug Fixes

- **dittobench**: Advertise scored-path tool_endpoint on LongMem
  ([#1158](https://github.com/ditto-assistant/ditto-subnet/pull/1158),
  [`3f4f378`](https://github.com/ditto-assistant/ditto-subnet/commit/3f4f378eea2efabfb576b4f359a2f4bb6e22a54b))


## v0.112.1 (2026-08-26)

### Bug Fixes

- **platform**: Omit ledger metrics from inference-routes console
  ([#1161](https://github.com/ditto-assistant/ditto-subnet/pull/1161),
  [`d0580a8`](https://github.com/ditto-assistant/ditto-subnet/commit/d0580a8ccfabde1836736fde078f38236e279dd0))

- **platform**: Reject Cloud Run Kaniko compile failures as docker-build
  ([#1169](https://github.com/ditto-assistant/ditto-subnet/pull/1169),
  [`703c300`](https://github.com/ditto-assistant/ditto-subnet/commit/703c30087bb7a112552b2528c53abab565199ad4))


## v0.112.0 (2026-08-26)

### Bug Fixes

- **infra**: Grant Brian IAP via project IAM the apply SA can write
  ([#1165](https://github.com/ditto-assistant/ditto-subnet/pull/1165),
  [`516cda0`](https://github.com/ditto-assistant/ditto-subnet/commit/516cda077eefff4d02919e6bf1a98b50d6babaeb))

- **platform**: Fall Targon Kaniko deaths through to Cloud Run
  ([#1168](https://github.com/ditto-assistant/ditto-subnet/pull/1168),
  [`d2584a7`](https://github.com/ditto-assistant/ditto-subnet/commit/d2584a75171646ce3fb327dce5bfcb124f3eeb25))

### Features

- **infra**: Grant Brian subnet debug IAM on leftover VMs
  ([#1163](https://github.com/ditto-assistant/ditto-subnet/pull/1163),
  [`c3c6c25`](https://github.com/ditto-assistant/ditto-subnet/commit/c3c6c252155cd126ae39c59fb52494e439f5e097))


## v0.111.0 (2026-08-26)

### Bug Fixes

- **infra**: Allow targeted gcp-platform plans
  ([#1159](https://github.com/ditto-assistant/ditto-subnet/pull/1159),
  [`f0eb8ae`](https://github.com/ditto-assistant/ditto-subnet/commit/f0eb8aeafe0d6ad7de1d25dd06e7030dcb25a70e))

### Features

- **backroom**: Expose benchmark rollout start on MCP
  ([#1160](https://github.com/ditto-assistant/ditto-subnet/pull/1160),
  [`36fdef1`](https://github.com/ditto-assistant/ditto-subnet/commit/36fdef1f2299dce00ac51adee28f0f4fb0bb71a6))


## v0.110.7 (2026-08-25)

### Bug Fixes

- **platform**: Lease confirmation retests to the public-board champion
  ([#1157](https://github.com/ditto-assistant/ditto-subnet/pull/1157),
  [`d40cc78`](https://github.com/ditto-assistant/ditto-subnet/commit/d40cc781afaa970f5a8c20b5e7c8eaa84e7d3bf0))


## v0.110.6 (2026-08-25)

### Bug Fixes

- Shorten scoring lease from 430 to 180 minutes
  ([#1154](https://github.com/ditto-assistant/ditto-subnet/pull/1154),
  [`3c7adf2`](https://github.com/ditto-assistant/ditto-subnet/commit/3c7adf22ae88cb330ed02dcde194b6cdb42a63a8))


## v0.110.5 (2026-08-25)

### Bug Fixes

- **platform**: Admit Cloud Run smoke with embedding sidecar
  ([#1155](https://github.com/ditto-assistant/ditto-subnet/pull/1155),
  [`56e4a40`](https://github.com/ditto-assistant/ditto-subnet/commit/56e4a408cef6058e40c378b6891cf3a70c2c1234))


## v0.110.4 (2026-08-25)

### Bug Fixes

- **platform**: Do not crash Cloud Run smoke on frozen registry_auth
  ([#1153](https://github.com/ditto-assistant/ditto-subnet/pull/1153),
  [`5a797bc`](https://github.com/ditto-assistant/ditto-subnet/commit/5a797bc2ef3eed1d47f9a29656bb368a37e0f414))

- **platform**: Lease confirmation retests to a depth-zero champion
  ([#1152](https://github.com/ditto-assistant/ditto-subnet/pull/1152),
  [`5c2ad9a`](https://github.com/ditto-assistant/ditto-subnet/commit/5c2ad9a0a01b7304ab1645982e3bf84281bddfcb))


## v0.110.3 (2026-08-25)

### Bug Fixes

- **platform**: Smoke on Cloud Run after Targon timeout
  ([#1151](https://github.com/ditto-assistant/ditto-subnet/pull/1151),
  [`4f48a8d`](https://github.com/ditto-assistant/ditto-subnet/commit/4f48a8d4d12d640b4d09fde72a327ac7eb35e31b))


## v0.110.2 (2026-08-25)

### Bug Fixes

- **platform**: Issue LongMem confirmation to the live board king
  ([#1149](https://github.com/ditto-assistant/ditto-subnet/pull/1149),
  [`d358c36`](https://github.com/ditto-assistant/ditto-subnet/commit/d358c365648ba9280bfc9e9d2470b9504c4604ed))


## v0.110.1 (2026-08-25)

### Bug Fixes

- **dittobench**: Fund 48-case LongMem embedding seeds
  ([#1148](https://github.com/ditto-assistant/ditto-subnet/pull/1148),
  [`9f862e0`](https://github.com/ditto-assistant/ditto-subnet/commit/9f862e07b80b44b675c070f6dd5f92c1ac4af121))

- **platform**: Fail-retry targon screens after runtime timeout
  ([#1147](https://github.com/ditto-assistant/ditto-subnet/pull/1147),
  [`47be4ec`](https://github.com/ditto-assistant/ditto-subnet/commit/47be4ecf07a5e1defc3c55ee86c348e7a548247f))


## v0.110.0 (2026-08-24)

### Features

- **dittobench**: Run 48 LongMem cases with live fleet progress
  ([#1141](https://github.com/ditto-assistant/ditto-subnet/pull/1141),
  [`71c0720`](https://github.com/ditto-assistant/ditto-subnet/commit/71c0720b40ed877298e174540af285296a068f73))


## v0.109.2 (2026-08-24)

### Bug Fixes

- **platform**: Raise live chat RPM and wait out lane saturation
  ([#1145](https://github.com/ditto-assistant/ditto-subnet/pull/1145),
  [`b156404`](https://github.com/ditto-assistant/ditto-subnet/commit/b156404aaf4e87d833eb4b0e0cdf06aa8b5a8d73))


## v0.109.1 (2026-08-24)

### Bug Fixes

- **platform**: Show shadow LongMem scores and live fleet progress
  ([#1136](https://github.com/ditto-assistant/ditto-subnet/pull/1136),
  [`73a045a`](https://github.com/ditto-assistant/ditto-subnet/commit/73a045ab43e12acedac62a878ee24829deea64dc))


## v0.109.0 (2026-08-24)

### Documentation

- **skills**: Add miner-comms for Discord replies
  ([#1134](https://github.com/ditto-assistant/ditto-subnet/pull/1134),
  [`b03eba6`](https://github.com/ditto-assistant/ditto-subnet/commit/b03eba68f94756cbb44a347c4e5a6979684222e4))

### Features

- **platform**: Give Backroom audited MCP access to the inference trace archive
  ([#1135](https://github.com/ditto-assistant/ditto-subnet/pull/1135),
  [`89abcf0`](https://github.com/ditto-assistant/ditto-subnet/commit/89abcf0f6a7408f29b447f0ae411fa335e04ccdb))


## v0.108.0 (2026-08-24)

### Bug Fixes

- **platform**: Name public pipeline infrastructure failure codes
  ([#1132](https://github.com/ditto-assistant/ditto-subnet/pull/1132),
  [`d147de5`](https://github.com/ditto-assistant/ditto-subnet/commit/d147de5bf1b05ad71b72d1d604beca0dcd247ac8))

### Features

- **dittobench**: Attribute relayed inference calls to their run and case
  ([#1081](https://github.com/ditto-assistant/ditto-subnet/pull/1081),
  [`faf1690`](https://github.com/ditto-assistant/ditto-subnet/commit/faf1690a259dae8b2661d470d8cb65c23c95b8f1))

- **model-relay**: Capture every brokered inference call to S3 trace buckets
  ([#1079](https://github.com/ditto-assistant/ditto-subnet/pull/1079),
  [`2cc12c0`](https://github.com/ditto-assistant/ditto-subnet/commit/2cc12c00737fb45824b5d2f43d75eb1728011890))


## v0.107.1 (2026-08-23)

### Bug Fixes

- **mine**: Pin harness that connects Turso per overlapping /run
  ([#1125](https://github.com/ditto-assistant/ditto-subnet/pull/1125),
  [`ffe4041`](https://github.com/ditto-assistant/ditto-subnet/commit/ffe4041bc9e682c1e3190e56e9e454986ef8206a))


## v0.107.0 (2026-08-23)

### Bug Fixes

- **screener**: Screen starter-kit with Kaniko identity contract
  ([#1069](https://github.com/ditto-assistant/ditto-subnet/pull/1069),
  [`afd58d3`](https://github.com/ditto-assistant/ditto-subnet/commit/afd58d379756475cb3b21aecd2f3a15d6a5d30e7))

- **screener**: Start capacity controller on drifted systemd units
  ([#1114](https://github.com/ditto-assistant/ditto-subnet/pull/1114),
  [`c04cb23`](https://github.com/ditto-assistant/ditto-subnet/commit/c04cb23d4808156d4e0d01bf7931b3ea21f279f7))

### Features

- **screener**: Run L1 L2 L3 in one Targon rental
  ([#1090](https://github.com/ditto-assistant/ditto-subnet/pull/1090),
  [`46aa715`](https://github.com/ditto-assistant/ditto-subnet/commit/46aa715aaa5d0e8791a284adc0b3ac66c2576462))


## v0.106.6 (2026-08-23)

### Bug Fixes

- **bench**: Keep LongMem mix after enforce ablation completion
  ([#1113](https://github.com/ditto-assistant/ditto-subnet/pull/1113),
  [`63c4779`](https://github.com/ditto-assistant/ditto-subnet/commit/63c4779a490deb30d56bf8243d4d4ea14a576f35))


## v0.106.5 (2026-08-23)

### Bug Fixes

- **bench**: Qualify shadow LongMem after observational ablation drop
  ([#1110](https://github.com/ditto-assistant/ditto-subnet/pull/1110),
  [`303883d`](https://github.com/ditto-assistant/ditto-subnet/commit/303883dfb7b52dcd910ff179860639718058b572))


## v0.106.4 (2026-08-22)

### Bug Fixes

- **platform**: Reap crashed Targon Kaniko replicas immediately
  ([#1111](https://github.com/ditto-assistant/ditto-subnet/pull/1111),
  [`587c7a2`](https://github.com/ditto-assistant/ditto-subnet/commit/587c7a261d5ac884997ff72daefa56d2fba1418b))

### Chores

- **skills**: Apply backroom review bar in /mine before upload
  ([#1106](https://github.com/ditto-assistant/ditto-subnet/pull/1106),
  [`67c9dd8`](https://github.com/ditto-assistant/ditto-subnet/commit/67c9dd8fbc309e707980865819cc663c4727162a))

- **skills**: Document overlapping /run and stack trunk fallback
  ([#1107](https://github.com/ditto-assistant/ditto-subnet/pull/1107),
  [`91b316b`](https://github.com/ditto-assistant/ditto-subnet/commit/91b316b9782bbfe6256247e7489c35aa5215a7ff))

### Documentation

- **skills**: Cover localstack scoring and foundry cheatcodes
  ([#1102](https://github.com/ditto-assistant/ditto-subnet/pull/1102),
  [`02e3df0`](https://github.com/ditto-assistant/ditto-subnet/commit/02e3df08f37be5bc4484dc7aab47d7afed401404))


## v0.106.3 (2026-08-22)

### Bug Fixes

- **platform**: Reopen rejected auto-copy ATH holds
  ([#1104](https://github.com/ditto-assistant/ditto-subnet/pull/1104),
  [`9286773`](https://github.com/ditto-assistant/ditto-subnet/commit/9286773d860078cac9d10ecafc8c769bc17aac99))


## v0.106.2 (2026-08-22)

### Bug Fixes

- **inference**: Raise chat body, max tokens, and request budget
  ([#1094](https://github.com/ditto-assistant/ditto-subnet/pull/1094),
  [`9001e7f`](https://github.com/ditto-assistant/ditto-subnet/commit/9001e7fa601dbae367428581e3f7eea291518981))

- **validator**: Keep KOTH hysteresis with efficiency ranking
  ([#1099](https://github.com/ditto-assistant/ditto-subnet/pull/1099),
  [`9b14bb0`](https://github.com/ditto-assistant/ditto-subnet/commit/9b14bb04b080fbb2820b430c10eca0432c25bcba))


## v0.106.1 (2026-08-22)

### Bug Fixes

- **bench**: Raise confirmation embedding ablation budget
  ([#1100](https://github.com/ditto-assistant/ditto-subnet/pull/1100),
  [`465fa9a`](https://github.com/ditto-assistant/ditto-subnet/commit/465fa9ac931411fb82323d1d608593bb83f7fd46))


## v0.106.0 (2026-08-22)

### Features

- **dashboard**: Lead the overview with a masthead band
  ([#1096](https://github.com/ditto-assistant/ditto-subnet/pull/1096),
  [`aa19e3e`](https://github.com/ditto-assistant/ditto-subnet/commit/aa19e3e5670adad34ea5b352b68c4aec328171ff))


## v0.105.4 (2026-08-22)

### Bug Fixes

- **platform**: Show v11 memory timeline
  ([#1095](https://github.com/ditto-assistant/ditto-subnet/pull/1095),
  [`2a8f4ee`](https://github.com/ditto-assistant/ditto-subnet/commit/2a8f4eef0bbdfcd0f3080d72829ed39691564a01))


## v0.105.3 (2026-08-22)

### Bug Fixes

- **backroom**: Parse unused-reader LongMem zero evidence
  ([#1097](https://github.com/ditto-assistant/ditto-subnet/pull/1097),
  [`bd5d656`](https://github.com/ditto-assistant/ditto-subnet/commit/bd5d6561b2ba9ef06556a6ac98ca4c729b30dad7))


## v0.105.2 (2026-08-22)

### Bug Fixes

- **platform**: Stop comparing ablation evidence and profile contracts
  ([#1084](https://github.com/ditto-assistant/ditto-subnet/pull/1084),
  [`96a5499`](https://github.com/ditto-assistant/ditto-subnet/commit/96a54999b5bc46afe04057e3e2b85f2e6d62caba))


## v0.105.1 (2026-08-22)

### Bug Fixes

- **platform**: Keep lineage time on sub-dethrone improvements
  ([#1092](https://github.com/ditto-assistant/ditto-subnet/pull/1092),
  [`9dac18b`](https://github.com/ditto-assistant/ditto-subnet/commit/9dac18b165e7282fe9e87df642695fd3f1baf0a8))


## v0.105.0 (2026-08-22)

### Features

- **preview**: Add plan validation and secure mock controls
  ([#1067](https://github.com/ditto-assistant/ditto-subnet/pull/1067),
  [`0e8d4d6`](https://github.com/ditto-assistant/ditto-subnet/commit/0e8d4d61daf4c3f5a6ab264b34da39011808a72a))


## v0.104.1 (2026-08-22)

### Bug Fixes

- **platform**: Refuse retry grants for agent-attributable exhaustion
  ([#1046](https://github.com/ditto-assistant/ditto-subnet/pull/1046),
  [`9ed99a4`](https://github.com/ditto-assistant/ditto-subnet/commit/9ed99a4e97e4d7d604dfbfa236e44ad39ca413a7))


## v0.104.0 (2026-08-22)

### Features

- **screener**: Lead on StoryArc, money formatter, world_shape_rule
  ([#1085](https://github.com/ditto-assistant/ditto-subnet/pull/1085),
  [`d43cb96`](https://github.com/ditto-assistant/ditto-subnet/commit/d43cb961b2c69263ee7f3c23fcff98b5811641f1))


## v0.103.3 (2026-08-22)

### Bug Fixes

- **platform**: Answer inference runtime metrics in seconds, not minutes
  ([#1071](https://github.com/ditto-assistant/ditto-subnet/pull/1071),
  [`1bd0a73`](https://github.com/ditto-assistant/ditto-subnet/commit/1bd0a7321a40729ed865d20c8f6dd3197e6beec5))

- **platform**: Mint every tooltip description id from one counter
  ([#1080](https://github.com/ditto-assistant/ditto-subnet/pull/1080),
  [`6d86da6`](https://github.com/ditto-assistant/ditto-subnet/commit/6d86da62e31b6ca71f1ba2d0414ae3f292f56e86))

- **platform**: Reclaim idle retest leases and widen eviction
  ([#1078](https://github.com/ditto-assistant/ditto-subnet/pull/1078),
  [`b4c07a9`](https://github.com/ditto-assistant/ditto-subnet/commit/b4c07a901ec75ad12615749aa3b19faf588c47e1))


## v0.103.2 (2026-08-22)

### Bug Fixes

- **platform**: Persist allowlisted confirmation prepare-report 409s
  ([#1077](https://github.com/ditto-assistant/ditto-subnet/pull/1077),
  [`d8388c9`](https://github.com/ditto-assistant/ditto-subnet/commit/d8388c9e79d153a6f4802a77ccea78d750dd5f85))


## v0.103.1 (2026-08-22)

### Bug Fixes

- **platform**: Rank by lineage time and keep the best score
  ([#1064](https://github.com/ditto-assistant/ditto-subnet/pull/1064),
  [`0bfe31c`](https://github.com/ditto-assistant/ditto-subnet/commit/0bfe31c7f95ed4f5c71614c7a3b524265f8d1754))

### Chores

- **bench**: Remove dead per-case inference gate code
  ([#1059](https://github.com/ditto-assistant/ditto-subnet/pull/1059),
  [`6d983a3`](https://github.com/ditto-assistant/ditto-subnet/commit/6d983a3e539ffc4173c4fe1b64c786bb32ae2874))

### Refactoring

- **platform**: One shared /public/weights resource for the dashboard
  ([#1072](https://github.com/ditto-assistant/ditto-subnet/pull/1072),
  [`95702f2`](https://github.com/ditto-assistant/ditto-subnet/commit/95702f223094ade12969e8743fdfe62fdf776060))


## v0.103.0 (2026-08-21)

### Features

- **platform**: Put the payout countdown in the rail as a live clock
  ([#1068](https://github.com/ditto-assistant/ditto-subnet/pull/1068),
  [`8924bdc`](https://github.com/ditto-assistant/ditto-subnet/commit/8924bdcb57991deada4295b09fac77caacea4e49))


## v0.102.0 (2026-08-21)

### Features

- **platform**: Count down to the next weight fold and emission payout
  ([#1065](https://github.com/ditto-assistant/ditto-subnet/pull/1065),
  [`21a9308`](https://github.com/ditto-assistant/ditto-subnet/commit/21a930843dd3696db4aba6f040fbe057d3d4c162))


## v0.101.0 (2026-08-21)

### Features

- Add /mine skill and default local practice to live bench 11
  ([#1056](https://github.com/ditto-assistant/ditto-subnet/pull/1056),
  [`78d5b1a`](https://github.com/ditto-assistant/ditto-subnet/commit/78d5b1af4b5b446a0afe1dbdf89dbb0955fd9b64))


## v0.100.5 (2026-08-21)

### Bug Fixes

- **platform**: Yield idle retests when a newer family agent needs quorum
  ([#1062](https://github.com/ditto-assistant/ditto-subnet/pull/1062),
  [`9405258`](https://github.com/ditto-assistant/ditto-subnet/commit/9405258a5952594bc56dea3a0cc3115ac8a49307))


## v0.100.4 (2026-08-21)

### Bug Fixes

- **bench**: Accept 430-minute inference grant activations
  ([#1058](https://github.com/ditto-assistant/ditto-subnet/pull/1058),
  [`89d89a0`](https://github.com/ditto-assistant/ditto-subnet/commit/89d89a0cca9a5d63cbe209043ccb793de26d9b71))


## v0.100.3 (2026-08-21)

### Bug Fixes

- **bench**: Session-scoped v10+ tool provenance under concurrent /run
  ([#1054](https://github.com/ditto-assistant/ditto-subnet/pull/1054),
  [`ebf8556`](https://github.com/ditto-assistant/ditto-subnet/commit/ebf855639555b1245f93d20b163d61a9a3dcc880))


## v0.100.2 (2026-08-21)

### Bug Fixes

- **platform**: Pair renamed copy-review source diffs
  ([#1052](https://github.com/ditto-assistant/ditto-subnet/pull/1052),
  [`c5a7062`](https://github.com/ditto-assistant/ditto-subnet/commit/c5a70626d491e190b1bf157258ffe72c2767b8e6))


## v0.100.1 (2026-08-21)

### Bug Fixes

- **platform**: Require padding growth for copy-gate containment
  ([#1049](https://github.com/ditto-assistant/ditto-subnet/pull/1049),
  [`5d36fa4`](https://github.com/ditto-assistant/ditto-subnet/commit/5d36fa4541000ca45236386530e20b46d3be6712))


## v0.100.0 (2026-08-21)

### Bug Fixes

- Raise serial scoring timeout to 400 minutes
  ([#1048](https://github.com/ditto-assistant/ditto-subnet/pull/1048),
  [`4a2bcdf`](https://github.com/ditto-assistant/ditto-subnet/commit/4a2bcdfd8b3be5d5bf2881774f5bc5b0129603b2))

- **platform**: Require 15% residual growth for resubmission containment
  ([#1047](https://github.com/ditto-assistant/ditto-subnet/pull/1047),
  [`58bb118`](https://github.com/ditto-assistant/ditto-subnet/commit/58bb118f618f78a65841159423ade1ffb9c62b55))

### Features

- **bench**: Overlap /run without per-case inference URLs
  ([#1040](https://github.com/ditto-assistant/ditto-subnet/pull/1040),
  [`bea9a44`](https://github.com/ditto-assistant/ditto-subnet/commit/bea9a44e88e3363e9bfa62c03e7ba743b69a09fe))


## v0.99.9 (2026-08-21)

### Bug Fixes

- Raise chat body cap and pin platform middle-out
  ([#1045](https://github.com/ditto-assistant/ditto-subnet/pull/1045),
  [`c78e1a0`](https://github.com/ditto-assistant/ditto-subnet/commit/c78e1a0f844413c4a7e426c25b883df1885be826))

- Raise serial bench-11 scoring timeout to 150 minutes
  ([#1042](https://github.com/ditto-assistant/ditto-subnet/pull/1042),
  [`1e1c332`](https://github.com/ditto-assistant/ditto-subnet/commit/1e1c3323175b6c5039207a9b0e0961cd76d906ee))

- **model-relay**: Wait for postgres in gen-schema under set -e
  ([#1044](https://github.com/ditto-assistant/ditto-subnet/pull/1044),
  [`ed77b30`](https://github.com/ditto-assistant/ditto-subnet/commit/ed77b3092eb9b72ddf4cf4ec6dbc5f836140e91c))

### Chores

- Merge gcloud DB and Targon debug skills
  ([#1037](https://github.com/ditto-assistant/ditto-subnet/pull/1037),
  [`e390295`](https://github.com/ditto-assistant/ditto-subnet/commit/e39029533b239eecb2a0ecf1d8a586b2d8762817))


## v0.99.8 (2026-08-21)

### Bug Fixes

- **dittobench**: Accept kaniko docker-save config names
  ([#1036](https://github.com/ditto-assistant/ditto-subnet/pull/1036),
  [`36e8d11`](https://github.com/ditto-assistant/ditto-subnet/commit/36e8d11beb517880bad7fa841ce7aa314d7e8bea))


## v0.99.7 (2026-08-21)

### Bug Fixes

- **platform**: Deploy builder that parses kaniko tar config names
  ([#1035](https://github.com/ditto-assistant/ditto-subnet/pull/1035),
  [`70a9af0`](https://github.com/ditto-assistant/ditto-subnet/commit/70a9af05db62aa54d85746fee5024e17bee4a6f4))

### Chores

- Add read-only Targon rental logs debug skill
  ([#1033](https://github.com/ditto-assistant/ditto-subnet/pull/1033),
  [`3850a48`](https://github.com/ditto-assistant/ditto-subnet/commit/3850a48e415a93ec615222e3551e80e7563a0915))


## v0.99.6 (2026-08-21)

### Bug Fixes

- **screener**: Parse kaniko tar config digest names
  ([#1032](https://github.com/ditto-assistant/ditto-subnet/pull/1032),
  [`f872ef7`](https://github.com/ditto-assistant/ditto-subnet/commit/f872ef7079d4bc6e25ae04b89cacc13703fac579))


## v0.99.5 (2026-08-21)

### Bug Fixes

- **platform**: Stop leftover GCE builder claiming miner Kaniko
  ([#1031](https://github.com/ditto-assistant/ditto-subnet/pull/1031),
  [`5c1a50e`](https://github.com/ditto-assistant/ditto-subnet/commit/5c1a50e42732611799d7ff5842b2026015227908))

### Chores

- **deps**: Bump solid-js from 1.9.14 to 1.9.15 in /apps/platform/dashboard
  ([#1023](https://github.com/ditto-assistant/ditto-subnet/pull/1023),
  [`063374c`](https://github.com/ditto-assistant/ditto-subnet/commit/063374c830a639893f220d58ff43dca46ecfddab))


## v0.99.4 (2026-08-21)

### Bug Fixes

- **platform**: Treat nested Cloud Run execution refs as running
  ([#1029](https://github.com/ditto-assistant/ditto-subnet/pull/1029),
  [`b005872`](https://github.com/ditto-assistant/ditto-subnet/commit/b005872aeba7f9346dcfa58fb0320a937f7009b3))


## v0.99.3 (2026-08-21)

### Bug Fixes

- **platform**: Reap stale Targon inflight and detect Cloud Run running
  ([#1028](https://github.com/ditto-assistant/ditto-subnet/pull/1028),
  [`011b730`](https://github.com/ditto-assistant/ditto-subnet/commit/011b730b023e928b9d3e3bb379027a17f332ab4f))


## v0.99.2 (2026-08-21)

### Bug Fixes

- **platform**: Do not launch a stale Kaniko builder
  ([#1027](https://github.com/ditto-assistant/ditto-subnet/pull/1027),
  [`3893074`](https://github.com/ditto-assistant/ditto-subnet/commit/3893074955c36be32332ac130243c84f542fa9c6))


## v0.99.1 (2026-08-21)

### Bug Fixes

- **platform**: Pin Kaniko screened ids from tar config
  ([#1016](https://github.com/ditto-assistant/ditto-subnet/pull/1016),
  [`665ef8c`](https://github.com/ditto-assistant/ditto-subnet/commit/665ef8c33ccf32b30a21759fdacd48c972d7aa44))


## v0.99.0 (2026-08-21)

### Features

- **dittobench**: Accept gzip docker-save screened images
  ([#1012](https://github.com/ditto-assistant/ditto-subnet/pull/1012),
  [`d99cf29`](https://github.com/ditto-assistant/ditto-subnet/commit/d99cf290199f9d59cc7e0ed89f332aeb9c45f60b))


## v0.98.10 (2026-08-20)

### Bug Fixes

- **platform**: Pin Kaniko images from registry config digest
  ([#1011](https://github.com/ditto-assistant/ditto-subnet/pull/1011),
  [`d8f529a`](https://github.com/ditto-assistant/ditto-subnet/commit/d8f529a293110a813fac193318da37f92df3fd70))


## v0.98.9 (2026-08-20)

### Bug Fixes

- **dashboard**: Type confirmation progress across evidence versions
  ([#979](https://github.com/ditto-assistant/ditto-subnet/pull/979),
  [`86bcc5e`](https://github.com/ditto-assistant/ditto-subnet/commit/86bcc5e6ec6fec286e5315c002a7bc5bfb144ed3))

- **scoring**: Ingest v12 gates without false-zeroing gaps
  ([#976](https://github.com/ditto-assistant/ditto-subnet/pull/976),
  [`b5cc8c7`](https://github.com/ditto-assistant/ditto-subnet/commit/b5cc8c760632380175db2fadcb00a57bf52c34fc))

- **scoring**: Keep v12 answer-stuffing default on penalize
  ([#977](https://github.com/ditto-assistant/ditto-subnet/pull/977),
  [`44f6321`](https://github.com/ditto-assistant/ditto-subnet/commit/44f6321b47aa3a37cf16b5818aa2291ec895138e))

### Chores

- **tests**: Pin v12 on capability and confirmation regressions
  ([#978](https://github.com/ditto-assistant/ditto-subnet/pull/978),
  [`9f1d283`](https://github.com/ditto-assistant/ditto-subnet/commit/9f1d28366ee938ac99ea2337b9527aa0dbeec273))


## v0.98.8 (2026-08-20)

### Bug Fixes

- **platform**: Pin Targon screened images to config digest
  ([#1010](https://github.com/ditto-assistant/ditto-subnet/pull/1010),
  [`b223c7f`](https://github.com/ditto-assistant/ditto-subnet/commit/b223c7f54fd2c254f675d3a3ee387912903e415a))


## v0.98.7 (2026-08-20)

### Bug Fixes

- **dittobench**: Accept Kaniko attempt-scoped screened image tags
  ([#1008](https://github.com/ditto-assistant/ditto-subnet/pull/1008),
  [`b5e800f`](https://github.com/ditto-assistant/ditto-subnet/commit/b5e800fb5959a9174c2f9d55ecb1c3137fdb0a77))


## v0.98.6 (2026-08-20)

### Bug Fixes

- **platform**: Unstick screens after Cloud Run builder image misses
  ([#1006](https://github.com/ditto-assistant/ditto-subnet/pull/1006),
  [`6f202a2`](https://github.com/ditto-assistant/ditto-subnet/commit/6f202a21062b6aa8b9ed9cc67273e5439985cbc8))


## v0.98.5 (2026-08-20)

### Bug Fixes

- **inference**: Forward assistant reasoning traces to OpenRouter
  ([#1005](https://github.com/ditto-assistant/ditto-subnet/pull/1005),
  [`b110ea9`](https://github.com/ditto-assistant/ditto-subnet/commit/b110ea972eaca5df3afef43d11c422a55ce3face))


## v0.98.4 (2026-08-20)

### Bug Fixes

- **inference**: Heal conflicting reasoning aliases before OpenRouter
  ([#1001](https://github.com/ditto-assistant/ditto-subnet/pull/1001),
  [`2d497b0`](https://github.com/ditto-assistant/ditto-subnet/commit/2d497b015c9b31adbeb4806658edbaf63ef9aa4e))


## v0.98.3 (2026-08-20)

### Bug Fixes

- **platform**: Pin dataset after Targon smoke finalize
  ([#1003](https://github.com/ditto-assistant/ditto-subnet/pull/1003),
  [`ead48d1`](https://github.com/ditto-assistant/ditto-subnet/commit/ead48d16b703a7487fe2339c9f2722e0608ecb28))


## v0.98.2 (2026-08-20)

### Bug Fixes

- **platform**: Count inference tokens from receipts not estimates
  ([#999](https://github.com/ditto-assistant/ditto-subnet/pull/999),
  [`aa5b6e9`](https://github.com/ditto-assistant/ditto-subnet/commit/aa5b6e90abecc5df6464f1e055ee151e4e44abe5))


## v0.98.1 (2026-08-20)

### Bug Fixes

- **platform**: Accept gcp on public operations snapshot
  ([#1000](https://github.com/ditto-assistant/ditto-subnet/pull/1000),
  [`9164b7b`](https://github.com/ditto-assistant/ditto-subnet/commit/9164b7b4ddba17abae2c21fd7c49105ec2e2b871))


## v0.98.0 (2026-08-20)

### Features

- **backroom**: Expose validator fleet identity on MCP
  ([#997](https://github.com/ditto-assistant/ditto-subnet/pull/997),
  [`2ff6c44`](https://github.com/ditto-assistant/ditto-subnet/commit/2ff6c443eeeaa7e1ccb5205efea095c0252c3991))


## v0.97.0 (2026-08-20)

### Bug Fixes

- **platform**: Cap concurrent Targon screening rentals at 10
  ([#998](https://github.com/ditto-assistant/ditto-subnet/pull/998),
  [`7455df5`](https://github.com/ditto-assistant/ditto-subnet/commit/7455df5cd69d8bd32638d20eec0bbb7ecfdcc691))

- **platform**: Time out Targon rentals that never leave provisioning
  ([#991](https://github.com/ditto-assistant/ditto-subnet/pull/991),
  [`2771fcc`](https://github.com/ditto-assistant/ditto-subnet/commit/2771fcc4b2363e6d6df109d4520a7f7d3c94820f))

### Features

- **platform**: Fall back Targon screening lanes to Cloud Run
  ([#994](https://github.com/ditto-assistant/ditto-subnet/pull/994),
  [`2abbb5e`](https://github.com/ditto-assistant/ditto-subnet/commit/2abbb5e59d12ac8b6c8144e0046921635ffcf6b4))


## v0.96.6 (2026-08-20)

### Bug Fixes

- **platform**: Drop OpenRouter routing extras instead of 400ing them
  ([#992](https://github.com/ditto-assistant/ditto-subnet/pull/992),
  [`9d9a288`](https://github.com/ditto-assistant/ditto-subnet/commit/9d9a288e3bbd301c91f29d860a3f205098dcbe75))


## v0.96.5 (2026-08-20)

### Bug Fixes

- **platform**: Publish inference_request_rejected on the public pipeline
  ([#990](https://github.com/ditto-assistant/ditto-subnet/pull/990),
  [`5e41756`](https://github.com/ditto-assistant/ditto-subnet/commit/5e41756c53c2b0dcb5fcc97eef0be123dae42bd2))

- **platform**: Unfurl page-specific OG for dashboard shares
  ([#971](https://github.com/ditto-assistant/ditto-subnet/pull/971),
  [`f02bc7e`](https://github.com/ditto-assistant/ditto-subnet/commit/f02bc7ebdef5b22a153d69a6d69c269656abd40b))


## v0.96.4 (2026-08-20)

### Bug Fixes

- **platform**: Keep Targon Kaniko leases alive on a leftover pet
  ([#987](https://github.com/ditto-assistant/ditto-subnet/pull/987),
  [`73f296f`](https://github.com/ditto-assistant/ditto-subnet/commit/73f296f3b380ab561d087d30bcb727360ecbb1f6))


## v0.96.3 (2026-08-20)

### Bug Fixes

- **dittobench-api**: Fail-closed missing budget evidence
  ([#989](https://github.com/ditto-assistant/ditto-subnet/pull/989),
  [`f39af32`](https://github.com/ditto-assistant/ditto-subnet/commit/f39af32d193639ab431ca16cb01370371abc30b2))


## v0.96.2 (2026-08-20)

### Bug Fixes

- **platform**: Delete Kaniko rentals on complete
  ([#988](https://github.com/ditto-assistant/ditto-subnet/pull/988),
  [`4ca9eeb`](https://github.com/ditto-assistant/ditto-subnet/commit/4ca9eeb4d052ddfa9c456baa0342f62fe9b6444a))


## v0.96.1 (2026-08-19)

### Bug Fixes

- **validator**: Default managed stack auto-update on
  ([#975](https://github.com/ditto-assistant/ditto-subnet/pull/975),
  [`fa4692a`](https://github.com/ditto-assistant/ditto-subnet/commit/fa4692a73f1520dc86744911c1b4d3aa169f2129))


## v0.96.0 (2026-08-19)

### Bug Fixes

- **platform**: Align LongMem confirmation reader with scoring LLM relay
  ([#963](https://github.com/ditto-assistant/ditto-subnet/pull/963),
  [`f2e8991`](https://github.com/ditto-assistant/ditto-subnet/commit/f2e899107df7a39d71e3046806a7447a8c87da6a))

### Chores

- **ci**: Accept every conventional type the release tool parses
  ([#962](https://github.com/ditto-assistant/ditto-subnet/pull/962),
  [`b4b0f8d`](https://github.com/ditto-assistant/ditto-subnet/commit/b4b0f8d85117a1cc04e2f212b69dc9e65bad8701))

### Features

- **screener**: Remove nested Docker Targon worker lane
  ([#964](https://github.com/ditto-assistant/ditto-subnet/pull/964),
  [`4044afd`](https://github.com/ditto-assistant/ditto-subnet/commit/4044afdd567652ef77f3ba98b2ce4c5516440839))


## v0.95.3 (2026-08-19)

### Bug Fixes

- **scoring**: Do not charge miners for impossible allowance declines
  ([#972](https://github.com/ditto-assistant/ditto-subnet/pull/972),
  [`fe871fd`](https://github.com/ditto-assistant/ditto-subnet/commit/fe871fdff38d24d3a3db2bac1a86330ed3e4b966))


## v0.95.2 (2026-08-19)

### Bug Fixes

- **dashboard**: Show the KOTH crown clock not tarball upload
  ([#969](https://github.com/ditto-assistant/ditto-subnet/pull/969),
  [`edf8d91`](https://github.com/ditto-assistant/ditto-subnet/commit/edf8d915147f9020416a291e532d4e6124556398))

- **dashboard**: Stop comparing score column to dethrone bar
  ([#967](https://github.com/ditto-assistant/ditto-subnet/pull/967),
  [`12405eb`](https://github.com/ditto-assistant/ditto-subnet/commit/12405eb67db94ff7f04cf79a17f67fab9d8d6175))


## v0.95.1 (2026-08-19)

### Bug Fixes

- **platform**: Delete finished Targon one-shot rentals
  ([#968](https://github.com/ditto-assistant/ditto-subnet/pull/968),
  [`e8b388f`](https://github.com/ditto-assistant/ditto-subnet/commit/e8b388f501b5ef8ab683c0b3cd89eb0c5159225c))


## v0.95.0 (2026-08-19)

### Bug Fixes

- **dittobench**: Run v9 LongMem instrument against v11 subjects
  ([#959](https://github.com/ditto-assistant/ditto-subnet/pull/959),
  [`2496e19`](https://github.com/ditto-assistant/ditto-subnet/commit/2496e19af304043b9db748d370b1a3ebc57c0045))

- **platform**: Cooldown LongMem reissue after a failed ticket
  ([#960](https://github.com/ditto-assistant/ditto-subnet/pull/960),
  [`ca5375a`](https://github.com/ditto-assistant/ditto-subnet/commit/ca5375a19f1bc88b1d551c0f10bc68cc87719302))

### Features

- **platform**: Attest Targon screens without a GCE screener fleet
  ([#956](https://github.com/ditto-assistant/ditto-subnet/pull/956),
  [`bf265ef`](https://github.com/ditto-assistant/ditto-subnet/commit/bf265ef09b894ebdf2c988e4ae436f153d3dd0b2))

- **screener**: Screen Targon health and L1 without nested Docker
  ([#955](https://github.com/ditto-assistant/ditto-subnet/pull/955),
  [`1befa6d`](https://github.com/ditto-assistant/ditto-subnet/commit/1befa6db20e3c9cba62d12a306e1ac8d7337143f))


## v0.94.0 (2026-08-19)

### Chores

- **ci**: Verify generated confirmation release assets
  ([#953](https://github.com/ditto-assistant/ditto-subnet/pull/953),
  [`5cfce4a`](https://github.com/ditto-assistant/ditto-subnet/commit/5cfce4aa560df13b8e861d81d587347da6f1538d))

### Features

- **screener**: Name L2 failures for Backroom diagnosis
  ([#958](https://github.com/ditto-assistant/ditto-subnet/pull/958),
  [`1aac69a`](https://github.com/ditto-assistant/ditto-subnet/commit/1aac69a397713ed7bb3ad7423c22dbd448557767))


## v0.93.0 (2026-08-19)

### Chores

- **agents**: Record LongMem confirmation as a permanent bench dimension
  ([#950](https://github.com/ditto-assistant/ditto-subnet/pull/950),
  [`08b63a4`](https://github.com/ditto-assistant/ditto-subnet/commit/08b63a4df6268875a6cbab5fc84866640b1d2943))

- **ci**: Accept docs and perf PR titles
  ([#951](https://github.com/ditto-assistant/ditto-subnet/pull/951),
  [`ffa6e13`](https://github.com/ditto-assistant/ditto-subnet/commit/ffa6e137ad917db49d98b7b70d10cd5c430e23fd))

- **contract**: Leave one generator for the wire-contract goldens
  ([#949](https://github.com/ditto-assistant/ditto-subnet/pull/949),
  [`9844d4d`](https://github.com/ditto-assistant/ditto-subnet/commit/9844d4dc0da3973413f4c8baf53d86ace0f71245))

### Features

- **screener**: Put L1 model and timeout on Backroom settings
  ([#952](https://github.com/ditto-assistant/ditto-subnet/pull/952),
  [`e9c7a9b`](https://github.com/ditto-assistant/ditto-subnet/commit/e9c7a9b355bec4460056b21d1d50025fe1ffaa77))

- **screener**: Raise L1 source-review budget to 200 steps / 8MB
  ([#948](https://github.com/ditto-assistant/ditto-subnet/pull/948),
  [`93e6f01`](https://github.com/ditto-assistant/ditto-subnet/commit/93e6f011f39b3c425bed45458e32e079b54ea782))


## v0.92.2 (2026-08-19)

### Bug Fixes

- **confirmation**: Run the LongMem confirmation lane at every supported epoch
  ([#946](https://github.com/ditto-assistant/ditto-subnet/pull/946),
  [`a395f55`](https://github.com/ditto-assistant/ditto-subnet/commit/a395f55b0e7d63828f3f8d98898c71b42251709d))


## v0.92.1 (2026-08-19)

### Bug Fixes

- **backroom**: Extend staff session lifetime to 7 days
  ([#947](https://github.com/ditto-assistant/ditto-subnet/pull/947),
  [`d605e19`](https://github.com/ditto-assistant/ditto-subnet/commit/d605e1965775094532d64878db8fe7d519dcfa46))


## v0.92.0 (2026-08-19)

### Features

- Make harness stderr obtainable by operators and miners
  ([#778](https://github.com/ditto-assistant/ditto-subnet/pull/778),
  [`6474b6a`](https://github.com/ditto-assistant/ditto-subnet/commit/6474b6a2c05be7ad27221a3d4d4b9b1bab35f9e9))


## v0.91.1 (2026-08-19)

### Bug Fixes

- **dittobench**: Mask every private bench version on the harness wire
  ([#945](https://github.com/ditto-assistant/ditto-subnet/pull/945),
  [`01b1c2a`](https://github.com/ditto-assistant/ditto-subnet/commit/01b1c2af06257ee3893e3459ac0851b787cf4728))


## v0.91.0 (2026-08-19)

### Features

- **platform**: Show why the KOTH crown did not move
  ([#940](https://github.com/ditto-assistant/ditto-subnet/pull/940),
  [`44c395c`](https://github.com/ditto-assistant/ditto-subnet/commit/44c395c66b9001d5d401596954ade1596a14c2e8))


## v0.90.0 (2026-08-19)

### Bug Fixes

- **validator**: Honor supports_confirmation on LongMem leases
  ([#941](https://github.com/ditto-assistant/ditto-subnet/pull/941),
  [`804d159`](https://github.com/ditto-assistant/ditto-subnet/commit/804d1597a0ea45c41c829e4d048fb971bba3be2c))

### Features

- **dashboard**: Make miner avatars read as identity, not favicons
  ([#943](https://github.com/ditto-assistant/ditto-subnet/pull/943),
  [`79b0aee`](https://github.com/ditto-assistant/ditto-subnet/commit/79b0aeed836943f01ddfd31e5b74e003010322f9))

- **dashboard**: Make the miner panel scannable instead of a wall
  ([#944](https://github.com/ditto-assistant/ditto-subnet/pull/944),
  [`9d5ab72`](https://github.com/ditto-assistant/ditto-subnet/commit/9d5ab729288871c87dcab7b26cecfba932cf6d62))

- **platform**: Ship the bench v12 contract as an operator rollout target
  ([#942](https://github.com/ditto-assistant/ditto-subnet/pull/942),
  [`6166a41`](https://github.com/ditto-assistant/ditto-subnet/commit/6166a412082fce8fa67a61737f0a5d10f65346f8))


## v0.89.0 (2026-08-18)

### Bug Fixes

- **validator**: Verify confirmation receipts on every confirmation bench version
  ([#938](https://github.com/ditto-assistant/ditto-subnet/pull/938),
  [`c915961`](https://github.com/ditto-assistant/ditto-subnet/commit/c91596145157cc5de2a545b9d7811aee059e1f95))

### Features

- **platform**: Use miner avatars as Open Graph images
  ([#939](https://github.com/ditto-assistant/ditto-subnet/pull/939),
  [`d80dc94`](https://github.com/ditto-assistant/ditto-subnet/commit/d80dc94aae9ab7ac756b8dcc6342c3c53cd8428a))


## v0.88.2 (2026-08-18)

### Bug Fixes

- **screener**: Isolate skopeo home under ProtectHome
  ([#937](https://github.com/ditto-assistant/ditto-subnet/pull/937),
  [`41d3725`](https://github.com/ditto-assistant/ditto-subnet/commit/41d372513897ae9e84b86eb30970f4127bdfcdb6))


## v0.88.1 (2026-08-18)

### Bug Fixes

- **confirmation**: Carry bench_version through the confirmation wire
  ([#934](https://github.com/ditto-assistant/ditto-subnet/pull/934),
  [`de1b8e4`](https://github.com/ditto-assistant/ditto-subnet/commit/de1b8e4fddfb0356a972eb41fe0b5f38220ad142))

### Chores

- **agents**: Add Dependabot security-review skill
  ([#933](https://github.com/ditto-assistant/ditto-subnet/pull/933),
  [`2cc5ed6`](https://github.com/ditto-assistant/ditto-subnet/commit/2cc5ed6a367f35d513d4d6b3bd5d849b15dad315))

- **agents**: Add the bench-version-bump skill
  ([#935](https://github.com/ditto-assistant/ditto-subnet/pull/935),
  [`d108d1a`](https://github.com/ditto-assistant/ditto-subnet/commit/d108d1abc289f2c42e1444d8ac7f421752bf83bf))

- **deps**: Bump golang.org/x/sys from 0.29.0 to 0.47.0 in /services/dittobench-api
  ([#725](https://github.com/ditto-assistant/ditto-subnet/pull/725),
  [`89f1b7a`](https://github.com/ditto-assistant/ditto-subnet/commit/89f1b7a177575b4f93659015ee882ea64e4dc06a))

- **deps**: Bump hashicorp/setup-packer in the actions group
  ([#732](https://github.com/ditto-assistant/ditto-subnet/pull/732),
  [`eeadf3c`](https://github.com/ditto-assistant/ditto-subnet/commit/eeadf3cd2c4a54019db57dbccd87a09010a91120))

- **deps**: Bump numpy from 2.5.1 to 2.5.2 in /workers/screener
  ([#728](https://github.com/ditto-assistant/ditto-subnet/pull/728),
  [`50c6190`](https://github.com/ditto-assistant/ditto-subnet/commit/50c61904e44246932cb40590bace16b19c3df100))

- **deps-dev**: Bump @testing-library/jest-dom from 7.0.0 to 7.0.1 in /apps/platform/dashboard
  ([#730](https://github.com/ditto-assistant/ditto-subnet/pull/730),
  [`6911f7b`](https://github.com/ditto-assistant/ditto-subnet/commit/6911f7ba7ea051608c1ae34b02275af75700b6a4))

- **deps-dev**: Bump @types/node from 26.1.2 to 26.2.0 in /apps/platform/dashboard
  ([#731](https://github.com/ditto-assistant/ditto-subnet/pull/731),
  [`9fc1ac3`](https://github.com/ditto-assistant/ditto-subnet/commit/9fc1ac3a6ffbb442c2e7f9416c01c6c66ffe934a))

- **deps-dev**: Bump oxlint from 1.77.0 to 1.78.0 in /apps/platform/dashboard
  ([#726](https://github.com/ditto-assistant/ditto-subnet/pull/726),
  [`0f409b6`](https://github.com/ditto-assistant/ditto-subnet/commit/0f409b679a759e2c0720a7cd35a7a8a2a8a2f3fb))

- **deps-dev**: Bump vite from 8.2.0 to 8.2.1 in /apps/platform/dashboard
  ([#729](https://github.com/ditto-assistant/ditto-subnet/pull/729),
  [`9913a4e`](https://github.com/ditto-assistant/ditto-subnet/commit/9913a4ee031c2a48369829fbfd48bd59f4eac34a))

- **deps-dev**: Update setuptools requirement from <84,>=77 to >=77,<85 in
  /services/dittobench-api/integrations/hermes
  ([#727](https://github.com/ditto-assistant/ditto-subnet/pull/727),
  [`94ea5fd`](https://github.com/ditto-assistant/ditto-subnet/commit/94ea5fdefee485272b252f4bf1dc87ef280bc0d9))


## v0.88.0 (2026-08-18)

### Bug Fixes

- **platform**: Keep a live bench live after holds and rejects
  ([#931](https://github.com/ditto-assistant/ditto-subnet/pull/931),
  [`cba27c8`](https://github.com/ditto-assistant/ditto-subnet/commit/cba27c82f375bef5b8cfe7f244c2e6875dba76ff))

- **platform**: Name same-miner rejected ancestors in hold notice
  ([#928](https://github.com/ditto-assistant/ditto-subnet/pull/928),
  [`6236a12`](https://github.com/ditto-assistant/ditto-subnet/commit/6236a1286ec6226a0a8c8af33541ab3e773901dd))

- **screener**: Use dest-authfile on skopeo 1.18
  ([#930](https://github.com/ditto-assistant/ditto-subnet/pull/930),
  [`729987e`](https://github.com/ditto-assistant/ditto-subnet/commit/729987e81c46caf0eb27493d3dbe8c860bb8aa99))

### Features

- **bench**: Private bench v12 — layered anti-emulation defense
  ([#932](https://github.com/ditto-assistant/ditto-subnet/pull/932),
  [`95fc780`](https://github.com/ditto-assistant/ditto-subnet/commit/95fc78076638c750851c72478f011d3f4da2f4ee))

- **screener**: Give L1 Luna a real budget and Backroom MCP debug
  ([#908](https://github.com/ditto-assistant/ditto-subnet/pull/908),
  [`afd3be5`](https://github.com/ditto-assistant/ditto-subnet/commit/afd3be5370e2ba40e9d9eab032abb331207cb4d5))


## v0.87.1 (2026-08-18)

### Bug Fixes

- **platform**: Close leftover rollouts without muting current retests
  ([#929](https://github.com/ditto-assistant/ditto-subnet/pull/929),
  [`77564ac`](https://github.com/ditto-assistant/ditto-subnet/commit/77564ac0d9c0e6b676f77893c308359f8a9fb2b0))


## v0.87.0 (2026-08-18)

### Features

- **miner-cli**: Print uvx login and pick local wallets
  ([#920](https://github.com/ditto-assistant/ditto-subnet/pull/920),
  [`4d17b28`](https://github.com/ditto-assistant/ditto-subnet/commit/4d17b285e37229673df1b16a8b198e34c5d14e97))


## v0.86.1 (2026-08-18)

### Bug Fixes

- **screener**: Format runtime smoke or-handled wrap
  ([#927](https://github.com/ditto-assistant/ditto-subnet/pull/927),
  [`3666147`](https://github.com/ditto-assistant/ditto-subnet/commit/36661476fd970e60208d951a4cfe7f367d945aef))

- **screener**: Smoke miner archives after gce consume
  ([#926](https://github.com/ditto-assistant/ditto-subnet/pull/926),
  [`71f7bee`](https://github.com/ditto-assistant/ditto-subnet/commit/71f7bee839e12c5e97aabac186feae2947d3869a))


## v0.86.0 (2026-08-18)

### Bug Fixes

- **screener**: Pass artifact registry creds on skopeo stdin
  ([#923](https://github.com/ditto-assistant/ditto-subnet/pull/923),
  [`a1d7046`](https://github.com/ditto-assistant/ditto-subnet/commit/a1d70463eebeed994f61d5b2d570f26c9b6fe993))

- **screener**: Wrap skopeo inspect failures for mypy
  ([#925](https://github.com/ditto-assistant/ditto-subnet/pull/925),
  [`854e327`](https://github.com/ditto-assistant/ditto-subnet/commit/854e3275bbe099ec31f9431982b3dcffc7a7a282))

### Chores

- **agents**: Combine backroom review skills
  ([#919](https://github.com/ditto-assistant/ditto-subnet/pull/919),
  [`a0b9e07`](https://github.com/ditto-assistant/ditto-subnet/commit/a0b9e0795692cb29cd53934177ddaf9b17c86c14))

### Features

- **platform**: Add dashboard SEO with 30s crawler snapshots
  ([#924](https://github.com/ditto-assistant/ditto-subnet/pull/924),
  [`6d33688`](https://github.com/ditto-assistant/ditto-subnet/commit/6d336887f42eaee6bfef20cc2c5c9c05720f4762))

- **screener**: Teach L1 the v12 two-limb and engine bar
  ([#918](https://github.com/ditto-assistant/ditto-subnet/pull/918),
  [`28b6303`](https://github.com/ditto-assistant/ditto-subnet/commit/28b63036f332d59abd4b2ffff2b0b5e52ca685cb))


## v0.85.0 (2026-08-18)

### Bug Fixes

- **dashboard**: Stop scored agent cards from remounting case rows
  ([#917](https://github.com/ditto-assistant/ditto-subnet/pull/917),
  [`42bc1bf`](https://github.com/ditto-assistant/ditto-subnet/commit/42bc1bfad1c3c605f5711a8031365e0cb3a5de90))

- **platform**: Keep desired bench live after a reject
  ([#913](https://github.com/ditto-assistant/ditto-subnet/pull/913),
  [`da494a3`](https://github.com/ditto-assistant/ditto-subnet/commit/da494a3990a1c0866d2d0b6441136972a5f3d4b4))

- **screener**: Promote kaniko oci tars for targon smoke
  ([#912](https://github.com/ditto-assistant/ditto-subnet/pull/912),
  [`b7c9a82`](https://github.com/ditto-assistant/ditto-subnet/commit/b7c9a82f58314e411f3ac04353b41655280e38b9))

- **screener**: Treat targon delete 137 bounce as torn down
  ([#910](https://github.com/ditto-assistant/ditto-subnet/pull/910),
  [`aad1272`](https://github.com/ditto-assistant/ditto-subnet/commit/aad1272415d63fc2c3c4499f7846482aa9754c46))

### Chores

- **docs**: Document handle claims and avatars in the miner CLI
  ([#915](https://github.com/ditto-assistant/ditto-subnet/pull/915),
  [`81f0b97`](https://github.com/ditto-assistant/ditto-subnet/commit/81f0b97f7def4900ba286d3a5b5cec0b68453879))

- **screener**: Flatten post-delete 404 return
  ([#916](https://github.com/ditto-assistant/ditto-subnet/pull/916),
  [`b509fc8`](https://github.com/ditto-assistant/ditto-subnet/commit/b509fc889a19beeeb06a48f7fe4e3fe9afd7d8ab))

- **screener**: Format kaniko oci archive helper
  ([#914](https://github.com/ditto-assistant/ditto-subnet/pull/914),
  [`4cae012`](https://github.com/ditto-assistant/ditto-subnet/commit/4cae012fede4bce568d4642f069127941e8d4cd4))

- **screener**: Format targon 137 teardown test
  ([#911](https://github.com/ditto-assistant/ditto-subnet/pull/911),
  [`eae1a60`](https://github.com/ditto-assistant/ditto-subnet/commit/eae1a605932e4d68a6d9aa9a2a95a9205bac4884))

### Features

- Add miner profiles, hotkey sign-in, and hosted MCP
  ([#899](https://github.com/ditto-assistant/ditto-subnet/pull/899),
  [`70340f4`](https://github.com/ditto-assistant/ditto-subnet/commit/70340f450d71b1d04f4e5d4b18f29126a40f9ce5))


## v0.84.2 (2026-08-17)

### Bug Fixes

- **platform**: Stop efficiency tiebreak saturating at the 1.1 cap
  ([#893](https://github.com/ditto-assistant/ditto-subnet/pull/893),
  [`f07720b`](https://github.com/ditto-assistant/ditto-subnet/commit/f07720b96467a11fd2b2f0d71622b8162e95a5a7))


## v0.84.1 (2026-08-17)

### Bug Fixes

- **screener**: Keep claimed runtime archives until smoke finishes
  ([#909](https://github.com/ditto-assistant/ditto-subnet/pull/909),
  [`ed47784`](https://github.com/ditto-assistant/ditto-subnet/commit/ed477845056e18e41ef560ca05d9a4156ff28abd))

### Chores

- **skills**: Promote nested skills to repo-root agents and claude
  ([#907](https://github.com/ditto-assistant/ditto-subnet/pull/907),
  [`4844554`](https://github.com/ditto-assistant/ditto-subnet/commit/484455489aeae5e1cc3cf64d84afe99af07897a6))


## v0.84.0 (2026-08-17)

### Bug Fixes

- **scoring**: Stop charging agents for an unfinished route challenge
  ([#900](https://github.com/ditto-assistant/ditto-subnet/pull/900),
  [`446ef91`](https://github.com/ditto-assistant/ditto-subnet/commit/446ef919f4000250fce0e6f033ab05a0b3acaed1))

### Features

- **backroom**: Add ATH precedent search and board-review skill
  ([#906](https://github.com/ditto-assistant/ditto-subnet/pull/906),
  [`081a5ca`](https://github.com/ditto-assistant/ditto-subnet/commit/081a5ca08bfa44fd49d691d7a7379d6e69c5871a))


## v0.83.6 (2026-08-17)

### Bug Fixes

- **screener**: Omit gated targon persistent-workload experiment
  ([#902](https://github.com/ditto-assistant/ditto-subnet/pull/902),
  [`f753e76`](https://github.com/ditto-assistant/ditto-subnet/commit/f753e76042d4ef9a75071feedf202846530df000))

- **screener**: Replace leftover targon images before delete
  ([#903](https://github.com/ditto-assistant/ditto-subnet/pull/903),
  [`dd8574b`](https://github.com/ditto-assistant/ditto-subnet/commit/dd8574bf5217019c6df768ba5a3dc879782a90d0))


## v0.83.5 (2026-08-17)

### Bug Fixes

- **platform**: Keep desired bench live after frozen-member bans
  ([#905](https://github.com/ditto-assistant/ditto-subnet/pull/905),
  [`15fc5b9`](https://github.com/ditto-assistant/ditto-subnet/commit/15fc5b998b0a52d1b50cc9e4da21cd2a2a7eacdb))


## v0.83.4 (2026-08-17)

### Bug Fixes

- **screener**: Hold targon one-shots until delete
  ([#901](https://github.com/ditto-assistant/ditto-subnet/pull/901),
  [`6f1bed4`](https://github.com/ditto-assistant/ditto-subnet/commit/6f1bed455ee6edf9e96095c02d8d26830d637aff))


## v0.83.3 (2026-08-17)

### Bug Fixes

- **platform**: Re-cut the rejected-resubmission lexical bar from production data
  ([#898](https://github.com/ditto-assistant/ditto-subnet/pull/898),
  [`af0df79`](https://github.com/ditto-assistant/ditto-subnet/commit/af0df79390722268c39d826ca82b1b23cac90ac0))


## v0.83.2 (2026-08-17)

### Bug Fixes

- **screener**: Sweep leftover targon one-shot rentals
  ([#892](https://github.com/ditto-assistant/ditto-subnet/pull/892),
  [`0fdc872`](https://github.com/ditto-assistant/ditto-subnet/commit/0fdc8720de320983efc5b297eabc8bf97bc0afef))


## v0.83.1 (2026-08-17)

### Bug Fixes

- **confirmation**: Follow the live benchmark and persist failure diagnostics
  ([#894](https://github.com/ditto-assistant/ditto-subnet/pull/894),
  [`4f69050`](https://github.com/ditto-assistant/ditto-subnet/commit/4f69050037e194a73c922e61f38ab8e334d83428))

- **validator**: Pay every bench version the fleet can execute
  ([#897](https://github.com/ditto-assistant/ditto-subnet/pull/897),
  [`83524c5`](https://github.com/ditto-assistant/ditto-subnet/commit/83524c5169ca9a5d3d48806587383131b76c9324))

### Chores

- **skills**: Symlink repo skills into claude skills
  ([#896](https://github.com/ditto-assistant/ditto-subnet/pull/896),
  [`16e6bc7`](https://github.com/ditto-assistant/ditto-subnet/commit/16e6bc7062173a750a091009b796310333ed8131))


## v0.83.0 (2026-08-17)

### Features

- **platform**: Let miners set a signed hotkey profile picture
  ([#880](https://github.com/ditto-assistant/ditto-subnet/pull/880),
  [`a2e7d6b`](https://github.com/ditto-assistant/ditto-subnet/commit/a2e7d6b4baf2313380fbd4e7f02f9767d7853da5))

- **platform**: Reserve miner handles via signed claims
  ([#865](https://github.com/ditto-assistant/ditto-subnet/pull/865),
  [`8ab46d1`](https://github.com/ditto-assistant/ditto-subnet/commit/8ab46d1056e2f6b765e154828d9cc6056ba2036f))


## v0.82.0 (2026-08-17)

### Features

- **platform**: Hold resubmissions of rejected artifacts
  ([#891](https://github.com/ditto-assistant/ditto-subnet/pull/891),
  [`32a1f14`](https://github.com/ditto-assistant/ditto-subnet/commit/32a1f14423d1ef89e49b1c660e3f27197cb80ced))


## v0.81.0 (2026-08-17)

### Bug Fixes

- **screener**: Degrade unconfigured builder lanes instead of crash-looping
  ([#890](https://github.com/ditto-assistant/ditto-subnet/pull/890),
  [`f4f0aa0`](https://github.com/ditto-assistant/ditto-subnet/commit/f4f0aa06c1c6cea790f272b1d9eabf401910bef6))

### Chores

- **infra**: Add a static inventory for the screener capacity controller
  ([#888](https://github.com/ditto-assistant/ditto-subnet/pull/888),
  [`69be175`](https://github.com/ditto-assistant/ditto-subnet/commit/69be1756efedb1355d8610902337105d03a05083))

### Features

- **validator**: Publish an allowlisted confirmation failure class
  ([#889](https://github.com/ditto-assistant/ditto-subnet/pull/889),
  [`8585055`](https://github.com/ditto-assistant/ditto-subnet/commit/858505561a1d4c31e54cf2e014a665cc9a436dc7))


## v0.80.1 (2026-08-16)

### Bug Fixes

- **platform**: Unpin curve-v3 efficiency schema from bench 9
  ([#885](https://github.com/ditto-assistant/ditto-subnet/pull/885),
  [`f04ecc9`](https://github.com/ditto-assistant/ditto-subnet/commit/f04ecc9dfe991621bb09f950382b5b4ded9e0ea4))

- **screener**: Stop the fleet bootstrap leaking a root-only ssh command
  ([#886](https://github.com/ditto-assistant/ditto-subnet/pull/886),
  [`672cea2`](https://github.com/ditto-assistant/ditto-subnet/commit/672cea283a40643e71796d950d1de20bedf4f463))


## v0.80.0 (2026-08-16)

### Features

- **screener**: Control Targon provider routing
  ([#704](https://github.com/ditto-assistant/ditto-subnet/pull/704),
  [`480353f`](https://github.com/ditto-assistant/ditto-subnet/commit/480353f74e4e21e5a5822e2cda6a2fd4ead676b2))


## v0.79.2 (2026-08-16)

### Bug Fixes

- **dittobench**: Score a proven zero-inference v10/v11 run as 0.00
  ([#883](https://github.com/ditto-assistant/ditto-subnet/pull/883),
  [`0249b03`](https://github.com/ditto-assistant/ditto-subnet/commit/0249b0370866763d4be4e7f965ed21d03738eeb8))


## v0.79.1 (2026-08-16)

### Bug Fixes

- **dashboard**: Quiet the fleet header to exceptions only
  ([#879](https://github.com/ditto-assistant/ditto-subnet/pull/879),
  [`3e0e170`](https://github.com/ditto-assistant/ditto-subnet/commit/3e0e170b2c06185b85996369abb57d47fb54456a))

- **platform**: Publish the score floor on the ranking scale it comes from
  ([#882](https://github.com/ditto-assistant/ditto-subnet/pull/882),
  [`bc8dd46`](https://github.com/ditto-assistant/ditto-subnet/commit/bc8dd46f678366f3d681f42c91c89f05b9821470))


## v0.79.0 (2026-08-16)

### Features

- **platform-dashboard**: Distill the validator fleet table to three columns
  ([#878](https://github.com/ditto-assistant/ditto-subnet/pull/878),
  [`7138fc3`](https://github.com/ditto-assistant/ditto-subnet/commit/7138fc3491d0ca81a1bc0c48d89b17863685f28c))


## v0.78.7 (2026-08-16)

### Bug Fixes

- **platform**: Project v9 base evidence for every carried-forward bench version
  ([#877](https://github.com/ditto-assistant/ditto-subnet/pull/877),
  [`6bd0dea`](https://github.com/ditto-assistant/ditto-subnet/commit/6bd0dea539f331fe8580b53921021b6d5b449f90))


## v0.78.6 (2026-08-16)

### Bug Fixes

- **validator**: Advertise bench v11 scorer capability
  ([#876](https://github.com/ditto-assistant/ditto-subnet/pull/876),
  [`0fc88cb`](https://github.com/ditto-assistant/ditto-subnet/commit/0fc88cbf82974ac4d4254801ae1f8e7451dedb4a))


## v0.78.5 (2026-08-16)

### Bug Fixes

- **scoring**: Narrow LongMem reader rejection attribution
  ([#875](https://github.com/ditto-assistant/ditto-subnet/pull/875),
  [`0eb40ad`](https://github.com/ditto-assistant/ditto-subnet/commit/0eb40ad3189c70aeec88973b89d87033fb867f9e))


## v0.78.4 (2026-08-16)

### Bug Fixes

- **release**: Expect bench v11 in the dittobench deploy identity gate
  ([#874](https://github.com/ditto-assistant/ditto-subnet/pull/874),
  [`8143634`](https://github.com/ditto-assistant/ditto-subnet/commit/8143634ffc0c341546db8177028d4774a0158735))


## v0.78.3 (2026-08-16)

### Bug Fixes

- **dittobench**: Settle v10/v11 case attribution so base evidence assembles
  ([#873](https://github.com/ditto-assistant/ditto-subnet/pull/873),
  [`f68d1fe`](https://github.com/ditto-assistant/ditto-subnet/commit/f68d1fe7e681e7d1490bc1e7af2a89fce47bca81))


## v0.78.2 (2026-08-16)

### Bug Fixes

- **tests**: Stop contract generators emitting from a stale protocol install
  ([#870](https://github.com/ditto-assistant/ditto-subnet/pull/870),
  [`c9ef64d`](https://github.com/ditto-assistant/ditto-subnet/commit/c9ef64d3d59f2aa33021d4952096b493b8fb6d2d))


## v0.78.1 (2026-08-16)

### Bug Fixes

- **dittobench**: Stop enforcing v9 case attribution on bench v10
  ([#872](https://github.com/ditto-assistant/ditto-subnet/pull/872),
  [`836dcc6`](https://github.com/ditto-assistant/ditto-subnet/commit/836dcc67e5ed1067a7bc259a3e4105b762f2a348))


## v0.78.0 (2026-08-16)

### Features

- **platform**: Ship the bench v11 contract as an operator rollout target
  ([#869](https://github.com/ditto-assistant/ditto-subnet/pull/869),
  [`b22b22f`](https://github.com/ditto-assistant/ditto-subnet/commit/b22b22f3d76ff7a34fa0915ce70a3c15cd9a7ad2))


## v0.77.1 (2026-08-16)

### Bug Fixes

- **scoring**: Attribute rejected LongMem reader requests
  ([#867](https://github.com/ditto-assistant/ditto-subnet/pull/867),
  [`2398b09`](https://github.com/ditto-assistant/ditto-subnet/commit/2398b09176ab73b7ea41dc93829ddb6f020941a8))

- **scoring**: Cap the KOTH dethrone band at the score left to win
  ([#868](https://github.com/ditto-assistant/ditto-subnet/pull/868),
  [`47dbbac`](https://github.com/ditto-assistant/ditto-subnet/commit/47dbbac1255e06a409a002a8e5a355db9db46ad5))

### Chores

- **agents**: Add local ditto-subnet github skill
  ([#866](https://github.com/ditto-assistant/ditto-subnet/pull/866),
  [`4ed8b59`](https://github.com/ditto-assistant/ditto-subnet/commit/4ed8b59e40b245ce40426c37aaa7df221ceb5c22))

- **tests**: Stop screener heartbeat tampering test racing the clock
  ([#864](https://github.com/ditto-assistant/ditto-subnet/pull/864),
  [`6448d16`](https://github.com/ditto-assistant/ditto-subnet/commit/6448d162914fdcc5a055f93b71471db1db5e7126))


## v0.77.0 (2026-08-16)

### Features

- **dittobench**: Execute private bench v11 with the v9 evidence stack
  ([#861](https://github.com/ditto-assistant/ditto-subnet/pull/861),
  [`aff0474`](https://github.com/ditto-assistant/ditto-subnet/commit/aff04749a7a5a96f485de6b70428d4172cfadbbf))


## v0.76.0 (2026-08-16)

### Chores

- **agent**: Add LongMem confirmation rollout skill
  ([#863](https://github.com/ditto-assistant/ditto-subnet/pull/863),
  [`4b6769b`](https://github.com/ditto-assistant/ditto-subnet/commit/4b6769bb44c6940cc994553c39edfafc6de937c5))

### Features

- **datagen**: Define private bench v11 anti-template-fitting contract
  ([#860](https://github.com/ditto-assistant/ditto-subnet/pull/860),
  [`e95904f`](https://github.com/ditto-assistant/ditto-subnet/commit/e95904f97ec469953116067b0331a7b2a66cec45))


## v0.75.4 (2026-08-16)

### Bug Fixes

- **scoring**: Carry the v9 evidence, gate, and curve-v3 stack forward to bench v10
  ([#859](https://github.com/ditto-assistant/ditto-subnet/pull/859),
  [`f44a3c9`](https://github.com/ditto-assistant/ditto-subnet/commit/f44a3c942d902ebde7b302974e062a78fa39c82f))


## v0.75.3 (2026-08-16)

### Bug Fixes

- **scoring**: Settle unused LongMem reader as zero
  ([`8b29417`](https://github.com/ditto-assistant/ditto-subnet/commit/8b2941751651a675d1a6e9b70631c88c3ca5e26b))


## v0.75.2 (2026-08-15)

### Bug Fixes

- **dittobench**: Run cross-encoder rerank on the blocking pool
  ([#853](https://github.com/ditto-assistant/ditto-subnet/pull/853),
  [`5addaaa`](https://github.com/ditto-assistant/ditto-subnet/commit/5addaaad399fd9474a316a8cc28f91e57d94eeaa))


## v0.75.1 (2026-08-15)

### Bug Fixes

- **platform-dashboard**: Clarify held KOTH crowns
  ([#857](https://github.com/ditto-assistant/ditto-subnet/pull/857),
  [`55fee45`](https://github.com/ditto-assistant/ditto-subnet/commit/55fee453be110e0991c20740d3862e6fe2541d7f))


## v0.75.0 (2026-08-15)

### Features

- **dashboard**: Surface current on-chain weights on leaderboard and fleet
  ([#856](https://github.com/ditto-assistant/ditto-subnet/pull/856),
  [`f97e70e`](https://github.com/ditto-assistant/ditto-subnet/commit/f97e70e5bfffe245110d1978f8f7dd62cf178cad))


## v0.74.1 (2026-08-15)

### Bug Fixes

- **scoring**: Seal LongMem case isolation
  ([`869024e`](https://github.com/ditto-assistant/ditto-subnet/commit/869024ef22d78d50a61e587e5893843613ae66dd))


## v0.74.0 (2026-08-15)

### Features

- **benchmark**: Add v10 runtime controls
  ([#851](https://github.com/ditto-assistant/ditto-subnet/pull/851),
  [`d39d9c3`](https://github.com/ditto-assistant/ditto-subnet/commit/d39d9c354c9d89736c4c0a1bd051a992f28bd930))


## v0.73.0 (2026-08-15)

### Features

- **dashboard**: Mobile card layouts for pipeline, fleet, and submissions
  ([#855](https://github.com/ditto-assistant/ditto-subnet/pull/855),
  [`34ea07e`](https://github.com/ditto-assistant/ditto-subnet/commit/34ea07e2e39c76fe8618427373238775d5c7818f))


## v0.72.0 (2026-08-15)

### Bug Fixes

- **platform**: Count only admitted validator work
  ([#854](https://github.com/ditto-assistant/ditto-subnet/pull/854),
  [`586a2a6`](https://github.com/ditto-assistant/ditto-subnet/commit/586a2a6dc4de6c3eb3a6c4d0546513b20d7b829c))

### Features

- **dashboard**: Split operations into pipeline and fleet pages with compact slot lines
  ([#852](https://github.com/ditto-assistant/ditto-subnet/pull/852),
  [`d826138`](https://github.com/ditto-assistant/ditto-subnet/commit/d826138230154503c2e572262c33c46c12f154e5))


## v0.71.0 (2026-08-15)

### Bug Fixes

- **scoring**: Isolate LongMem harness case failures
  ([#847](https://github.com/ditto-assistant/ditto-subnet/pull/847),
  [`b2b607d`](https://github.com/ditto-assistant/ditto-subnet/commit/b2b607dbcded26e20d76849a1706bc1aa7f8d8c1))

### Features

- **backroom**: Add inference runtime diagnostics
  ([#848](https://github.com/ditto-assistant/ditto-subnet/pull/848),
  [`ecdd681`](https://github.com/ditto-assistant/ditto-subnet/commit/ecdd681f582144cc330cbd96e916a16523907772))

- **dashboard**: Surface managed updater progress
  ([#849](https://github.com/ditto-assistant/ditto-subnet/pull/849),
  [`430aad9`](https://github.com/ditto-assistant/ditto-subnet/commit/430aad96fd86cadf026a438e62fa24edbbd0308a))


## v0.70.0 (2026-08-15)

### Bug Fixes

- **platform**: Show composites at six decimals on the board
  ([#845](https://github.com/ditto-assistant/ditto-subnet/pull/845),
  [`f5a5158`](https://github.com/ditto-assistant/ditto-subnet/commit/f5a5158d1b894b00b0c6eceaf0d3d37fa5079f54))

### Features

- **dashboard**: Reflow the leaderboard into cards on phones
  ([#846](https://github.com/ditto-assistant/ditto-subnet/pull/846),
  [`d3854d4`](https://github.com/ditto-assistant/ditto-subnet/commit/d3854d469de780ad1dcdb6cf3b245391c431ed98))


## v0.69.0 (2026-08-15)

### Bug Fixes

- **dittobench**: Advertise executable bench v10
  ([#841](https://github.com/ditto-assistant/ditto-subnet/pull/841),
  [`cf6df30`](https://github.com/ditto-assistant/ditto-subnet/commit/cf6df306f546e045bbbbcfd54541fac83415b87e))

- **dittobench**: Require model-backed v10 tool execution
  ([#843](https://github.com/ditto-assistant/ditto-subnet/pull/843),
  [`06908dd`](https://github.com/ditto-assistant/ditto-subnet/commit/06908ddcba53f40dd944a757f7fed4e1410a886e))

- **platform**: Ship benchmark v10 rollout contract
  ([#842](https://github.com/ditto-assistant/ditto-subnet/pull/842),
  [`9956355`](https://github.com/ditto-assistant/ditto-subnet/commit/9956355617f5f29b229e43b9a1aefec293b10a58))

### Features

- **datagen**: Add state-dependent v10 tool routing
  ([#837](https://github.com/ditto-assistant/ditto-subnet/pull/837),
  [`74a2f43`](https://github.com/ditto-assistant/ditto-subnet/commit/74a2f437d52c5702df5bdd6921e9ad1a624f4732))

- **datagen**: Define private bench v10 generator contract
  ([#836](https://github.com/ditto-assistant/ditto-subnet/pull/836),
  [`ca64cf9`](https://github.com/ditto-assistant/ditto-subnet/commit/ca64cf9b141c098265ea7b1cdc938b4b1837a39b))

- **datagen**: Gate v10 computed memory exposure
  ([#838](https://github.com/ditto-assistant/ditto-subnet/pull/838),
  [`61d5bc3`](https://github.com/ditto-assistant/ditto-subnet/commit/61d5bc39abf90229f46f8e9c78da95a8d7106b54))

- **dittobench**: Add private v10 deep-history profile
  ([#839](https://github.com/ditto-assistant/ditto-subnet/pull/839),
  [`d05ef0f`](https://github.com/ditto-assistant/ditto-subnet/commit/d05ef0fbef234d3fc780fcbed7499d355c83953d))

- **dittobench**: Add private v10 qualification gate
  ([#840](https://github.com/ditto-assistant/ditto-subnet/pull/840),
  [`890fb8e`](https://github.com/ditto-assistant/ditto-subnet/commit/890fb8e293bf21634055f19a1a79525c9021fdc2))


## v0.68.21 (2026-08-15)

### Bug Fixes

- **scoring**: Surface safe confirmation diagnostics
  ([`18b04c8`](https://github.com/ditto-assistant/ditto-subnet/commit/18b04c8d9c486c29edec50efed8463ec73315926))

### Chores

- **perf**: Harden profiling evidence workflow
  ([#834](https://github.com/ditto-assistant/ditto-subnet/pull/834),
  [`3847967`](https://github.com/ditto-assistant/ditto-subnet/commit/3847967190a3dc310de0b3360cfb4d9cee100185))


## v0.68.20 (2026-08-15)

### Bug Fixes

- **platform**: Show the efficiency tie-break as a direction
  ([#832](https://github.com/ditto-assistant/ditto-subnet/pull/832),
  [`d8ccd72`](https://github.com/ditto-assistant/ditto-subnet/commit/d8ccd7296fc2d3bfbee969cb3b513b5d45b786c2))

- **release**: Centralize post-merge verification
  ([#831](https://github.com/ditto-assistant/ditto-subnet/pull/831),
  [`7d50a83`](https://github.com/ditto-assistant/ditto-subnet/commit/7d50a83b807670edef05323ae42c09656cc761c1))


## v0.68.19 (2026-08-15)

### Bug Fixes

- **platform**: Allow disabled public disk ceiling
  ([#833](https://github.com/ditto-assistant/ditto-subnet/pull/833),
  [`68e2227`](https://github.com/ditto-assistant/ditto-subnet/commit/68e22279daea7d1dadf656319a5e54396eefc411))


## v0.68.18 (2026-08-15)

### Bug Fixes

- **platform**: Preserve scored agents during rescores
  ([#830](https://github.com/ditto-assistant/ditto-subnet/pull/830),
  [`79e3f9a`](https://github.com/ditto-assistant/ditto-subnet/commit/79e3f9a36210d30f2ca8047ab5a856de4431bbd5))


## v0.68.17 (2026-08-15)

### Bug Fixes

- **platform**: Enforce confirmation retry deadline
  ([#828](https://github.com/ditto-assistant/ditto-subnet/pull/828),
  [`6ff9e55`](https://github.com/ditto-assistant/ditto-subnet/commit/6ff9e55619bc274e0607b96cffbc71b3760b466c))

- **release**: Accelerate relay and controller deploys
  ([#829](https://github.com/ditto-assistant/ditto-subnet/pull/829),
  [`238ded1`](https://github.com/ditto-assistant/ditto-subnet/commit/238ded13caaee3ee5f8ff387ce1ed91eb3cbdd8f))


## v0.68.16 (2026-08-15)

### Bug Fixes

- **platform**: Prevent retry past relay deadline
  ([#827](https://github.com/ditto-assistant/ditto-subnet/pull/827),
  [`97cf9f6`](https://github.com/ditto-assistant/ditto-subnet/commit/97cf9f608ea70c07529f6ca71b6db727856e6b1d))


## v0.68.15 (2026-08-15)

### Bug Fixes

- **platform**: Expose active efficiency tiebreak
  ([#825](https://github.com/ditto-assistant/ditto-subnet/pull/825),
  [`c77ec54`](https://github.com/ditto-assistant/ditto-subnet/commit/c77ec543c2357cf707084df00a2d9d2cd757164c))

- **platform**: Persist validator name cache
  ([#822](https://github.com/ditto-assistant/ditto-subnet/pull/822),
  [`35648ad`](https://github.com/ditto-assistant/ditto-subnet/commit/35648ad72c7e4c5337760d92f11c1a25f1cf0f49))

- **platform**: Reuse pipeline ranking snapshot
  ([#821](https://github.com/ditto-assistant/ditto-subnet/pull/821),
  [`7df6752`](https://github.com/ditto-assistant/ditto-subnet/commit/7df67526718c7db9ca58946973aaa5f590b8cd2b))

- **protocol**: Accept additive JSON fields
  ([#823](https://github.com/ditto-assistant/ditto-subnet/pull/823),
  [`4199ca0`](https://github.com/ditto-assistant/ditto-subnet/commit/4199ca0a4ade2075afbde773316c67e3d1c69435))

- **scoring**: Preserve zero ablation usage fields
  ([`cf02a86`](https://github.com/ditto-assistant/ditto-subnet/commit/cf02a861294e71f036bdba1039b3bd97809b2d40))

- **validator**: Reclaim obsolete managed images
  ([#826](https://github.com/ditto-assistant/ditto-subnet/pull/826),
  [`d87a2ac`](https://github.com/ditto-assistant/ditto-subnet/commit/d87a2acba3c1737f14d5be199398a88f361e5673))


## v0.68.14 (2026-08-15)

### Bug Fixes

- **release**: Stage relay artifacts through gcs
  ([#820](https://github.com/ditto-assistant/ditto-subnet/pull/820),
  [`dfd0424`](https://github.com/ditto-assistant/ditto-subnet/commit/dfd04242e674b6b908cc3640491e32ec1fe136c0))


## v0.68.13 (2026-08-15)

### Bug Fixes

- **validator**: Preserve productive benchmark attempts
  ([#819](https://github.com/ditto-assistant/ditto-subnet/pull/819),
  [`ef043a3`](https://github.com/ditto-assistant/ditto-subnet/commit/ef043a34fa9d55c6f824c22bc3463ae9bfc7ab10))


## v0.68.12 (2026-08-15)

### Bug Fixes

- **scoring**: Classify LongMem harness failures
  ([`dab2175`](https://github.com/ditto-assistant/ditto-subnet/commit/dab21759b3e557a08ae7d28a3ad64393712f6a35))


## v0.68.11 (2026-08-15)

### Bug Fixes

- **platform**: Show family retest evidence
  ([#746](https://github.com/ditto-assistant/ditto-subnet/pull/746),
  [`f974c2f`](https://github.com/ditto-assistant/ditto-subnet/commit/f974c2f56d984423d8e3250e842320d82aea5406))


## v0.68.10 (2026-08-15)

### Bug Fixes

- **dittobench**: Queue embedding backpressure safely
  ([#805](https://github.com/ditto-assistant/ditto-subnet/pull/805),
  [`83898c2`](https://github.com/ditto-assistant/ditto-subnet/commit/83898c286c4d31b01b1de087b54f87b19fbd1456))


## v0.68.9 (2026-08-15)

### Bug Fixes

- **platform**: Route continual retests authoritatively
  ([#812](https://github.com/ditto-assistant/ditto-subnet/pull/812),
  [`139ab8f`](https://github.com/ditto-assistant/ditto-subnet/commit/139ab8f5690aec00664d97582a0ad73728a90822))

- **scoring**: Retry idempotent LongMem seeds
  ([`e494216`](https://github.com/ditto-assistant/ditto-subnet/commit/e4942165d034b2984192efc3a2ecb516cd96a641))


## v0.68.8 (2026-08-15)

### Bug Fixes

- **platform**: Extend LongMem reader backpressure recovery
  ([`6e10442`](https://github.com/ditto-assistant/ditto-subnet/commit/6e10442667ab7f5662ea8325df606567c5f6973f))


## v0.68.7 (2026-08-15)

### Bug Fixes

- **platform**: Retry pre-provider confirmation route misses
  ([`26b57ef`](https://github.com/ditto-assistant/ditto-subnet/commit/26b57ef5f59bfa168f6a39604ebde2fd5f77b60b))


## v0.68.6 (2026-08-15)

### Bug Fixes

- **scoring**: Tolerate unjudgeable LongMem cases
  ([#811](https://github.com/ditto-assistant/ditto-subnet/pull/811),
  [`b23c048`](https://github.com/ditto-assistant/ditto-subnet/commit/b23c04867eb58fa342222ed5886dce133e08b1d1))


## v0.68.5 (2026-08-15)

### Bug Fixes

- **platform**: Anchor the crown on the defended score
  ([#783](https://github.com/ditto-assistant/ditto-subnet/pull/783),
  [`224b3cc`](https://github.com/ditto-assistant/ditto-subnet/commit/224b3cc08fd57e9a4ab75bb60f27282858317559))

- **platform**: Represent an owner by its newest tied generation
  ([#786](https://github.com/ditto-assistant/ditto-subnet/pull/786),
  [`183163d`](https://github.com/ditto-assistant/ditto-subnet/commit/183163d55288c373091f0b9c81120f0f1107df2f))

- **release**: Standardize managed validator capacity
  ([#806](https://github.com/ditto-assistant/ditto-subnet/pull/806),
  [`816bc7a`](https://github.com/ditto-assistant/ditto-subnet/commit/816bc7a632e3db5023a81fd4a06af31ecd78a291))

### Chores

- **tests**: Harden LongMem retry accounting
  ([#810](https://github.com/ditto-assistant/ditto-subnet/pull/810),
  [`998562a`](https://github.com/ditto-assistant/ditto-subnet/commit/998562a9dfac64c3b9a5738d5e147375124b7447))


## v0.68.4 (2026-08-15)

### Bug Fixes

- **platform**: Retry LongMem confirmation backpressure
  ([`d228272`](https://github.com/ditto-assistant/ditto-subnet/commit/d2282726cc1af3cd9c976d9a283cfdc6a2cdb87e))


## v0.68.3 (2026-08-15)

### Bug Fixes

- **dittobench**: Route LongMem providers under ZDR
  ([#808](https://github.com/ditto-assistant/ditto-subnet/pull/808),
  [`6fd4570`](https://github.com/ditto-assistant/ditto-subnet/commit/6fd457059d76fb4fd86aaeaf86da715937ca5f8e))


## v0.68.2 (2026-08-15)

### Bug Fixes

- **dittobench**: Decode official LongMem numeric answers
  ([#807](https://github.com/ditto-assistant/ditto-subnet/pull/807),
  [`160d3ad`](https://github.com/ditto-assistant/ditto-subnet/commit/160d3ada26a9a26a33f6e54489e84c8884bc8ae9))


## v0.68.1 (2026-08-15)

### Bug Fixes

- **release**: Skip unrelated root verification
  ([#804](https://github.com/ditto-assistant/ditto-subnet/pull/804),
  [`d96b2ab`](https://github.com/ditto-assistant/ditto-subnet/commit/d96b2abd6c376e537606c39ae9b16fb9a8101514))


## v0.68.0 (2026-08-15)

### Bug Fixes

- **platform**: Accept LongMem embedding provider slug
  ([#803](https://github.com/ditto-assistant/ditto-subnet/pull/803),
  [`0f766b4`](https://github.com/ditto-assistant/ditto-subnet/commit/0f766b41779d60e3f98128879bcbf2208cd88303))

- **platform**: Reuse queue preview owner aliases
  ([#801](https://github.com/ditto-assistant/ditto-subnet/pull/801),
  [`7d3221a`](https://github.com/ditto-assistant/ditto-subnet/commit/7d3221a9c25b94b117ac7cc0294aa9acc056059d))

- **release**: Retire completed WSL updater bootstrap
  ([#800](https://github.com/ditto-assistant/ditto-subnet/pull/800),
  [`8e5112e`](https://github.com/ditto-assistant/ditto-subnet/commit/8e5112ea83ad6d37198dc21122af397ffc01e5b3))

### Features

- **dittobench**: Add relay delay-fingerprint shadow evidence for per-case model use
  ([#802](https://github.com/ditto-assistant/ditto-subnet/pull/802),
  [`e46bc53`](https://github.com/ditto-assistant/ditto-subnet/commit/e46bc5398f953593180812879da280a1995c9525))

- **validator**: Report managed updater status
  ([#777](https://github.com/ditto-assistant/ditto-subnet/pull/777),
  [`22fb4bb`](https://github.com/ditto-assistant/ditto-subnet/commit/22fb4bb8b6f5cfc757000d659fae0569f87bab19))


## v0.67.1 (2026-08-15)

### Bug Fixes

- **release**: Parallelize validator stack gates
  ([#798](https://github.com/ditto-assistant/ditto-subnet/pull/798),
  [`85795a7`](https://github.com/ditto-assistant/ditto-subnet/commit/85795a7b983473ebee8466c833a72df7f9e3822e))

- **release**: Restore frozen relay manifest
  ([#799](https://github.com/ditto-assistant/ditto-subnet/pull/799),
  [`b4ae0a5`](https://github.com/ditto-assistant/ditto-subnet/commit/b4ae0a553c90639561aec8dd79027bc955ccea95))


## v0.67.0 (2026-08-15)

### Bug Fixes

- **release**: Pin profiler compatibility source
  ([#795](https://github.com/ditto-assistant/ditto-subnet/pull/795),
  [`b0f0b79`](https://github.com/ditto-assistant/ditto-subnet/commit/b0f0b79c4cbfb67eecad3a663cb6d38a3c7aec14))

### Features

- **miner-cli**: Offer inline hotkey registration on a 1101 pre-check
  ([#776](https://github.com/ditto-assistant/ditto-subnet/pull/776),
  [`7c3b62e`](https://github.com/ditto-assistant/ditto-subnet/commit/7c3b62ee7516229208404702e0fd9154d10d05aa))

- **platform**: Raise inference concurrency ceiling to 512
  ([#797](https://github.com/ditto-assistant/ditto-subnet/pull/797),
  [`532bd7a`](https://github.com/ditto-assistant/ditto-subnet/commit/532bd7af7abe9c1461342b1a64144ff6172560cf))


## v0.66.3 (2026-08-15)

### Bug Fixes

- **release**: Restore frozen relay compatibility source
  ([#794](https://github.com/ditto-assistant/ditto-subnet/pull/794),
  [`a2211d9`](https://github.com/ditto-assistant/ditto-subnet/commit/a2211d904638ffde14f43a2a3f4aed68958ef1c1))


## v0.66.2 (2026-08-15)

### Bug Fixes

- **dittobench**: Accept ticket-scoped LongMem proxy
  ([#796](https://github.com/ditto-assistant/ditto-subnet/pull/796),
  [`f181faf`](https://github.com/ditto-assistant/ditto-subnet/commit/f181fafc08932ce5c79239950de8997a58d1d75a))


## v0.66.1 (2026-08-15)

### Bug Fixes

- **release**: Build relay compatibility beside scorers
  ([#793](https://github.com/ditto-assistant/ditto-subnet/pull/793),
  [`b5142ea`](https://github.com/ditto-assistant/ditto-subnet/commit/b5142ea37ae96b3a6e3987491af7f396ad9b7f19))


## v0.66.0 (2026-08-15)

### Bug Fixes

- **platform**: Skip unchanged efficiency materialization
  ([#792](https://github.com/ditto-assistant/ditto-subnet/pull/792),
  [`fd024b6`](https://github.com/ditto-assistant/ditto-subnet/commit/fd024b6d29e5f1a91033fc9fd572046ddc5d5815))

### Features

- **perf**: Add cross-runtime profiling
  ([#789](https://github.com/ditto-assistant/ditto-subnet/pull/789),
  [`6e07f14`](https://github.com/ditto-assistant/ditto-subnet/commit/6e07f14e8589ee9b73ac707d323473d1c95f91fe))


## v0.65.2 (2026-08-15)

### Bug Fixes

- **release**: Run semantic release without Docker
  ([#791](https://github.com/ditto-assistant/ditto-subnet/pull/791),
  [`1bbe2f2`](https://github.com/ditto-assistant/ditto-subnet/commit/1bbe2f2eac5220d4a659e0be26de7b712781864e))


## v0.65.1 (2026-08-15)

### Bug Fixes

- **platform**: Cache fresh scoring ledgers
  ([#790](https://github.com/ditto-assistant/ditto-subnet/pull/790),
  [`6aa42e2`](https://github.com/ditto-assistant/ditto-subnet/commit/6aa42e2d58aee11c82adc3451596846acf73ce38))

- **release**: Shard root source verification
  ([#788](https://github.com/ditto-assistant/ditto-subnet/pull/788),
  [`9a37da3`](https://github.com/ditto-assistant/ditto-subnet/commit/9a37da381067c5ad2d0e170baa244abc5466a57a))


## v0.65.0 (2026-08-14)

### Features

- **validator**: Publish LongMem heartbeat progress
  ([#768](https://github.com/ditto-assistant/ditto-subnet/pull/768),
  [`aed592c`](https://github.com/ditto-assistant/ditto-subnet/commit/aed592c240cb3dcadc32ffcb0ac8a93925b49381))


## v0.64.0 (2026-08-14)

### Bug Fixes

- **platform**: Share fleet-safe efficiency ledgers
  ([#775](https://github.com/ditto-assistant/ditto-subnet/pull/775),
  [`fb2c35e`](https://github.com/ditto-assistant/ditto-subnet/commit/fb2c35e4459cfb79ffdec3bf2c0840fb3178bab6))

- **platform**: Show paused validators in operations
  ([#781](https://github.com/ditto-assistant/ditto-subnet/pull/781),
  [`aba3d30`](https://github.com/ditto-assistant/ditto-subnet/commit/aba3d30a9d7bbb8e0b47927a838af93dad35ae2d))

### Features

- **platform**: Make hosted inference policy live
  ([#780](https://github.com/ditto-assistant/ditto-subnet/pull/780),
  [`ec5b8d9`](https://github.com/ditto-assistant/ditto-subnet/commit/ec5b8d9e2af76d90fb52044b9d604477710a7e5f))


## v0.63.6 (2026-08-14)

### Bug Fixes

- **release**: Cache verified scorer assets
  ([#785](https://github.com/ditto-assistant/ditto-subnet/pull/785),
  [`50a8935`](https://github.com/ditto-assistant/ditto-subnet/commit/50a8935f1ffff7f08a21b2603331686f161b55d8))


## v0.63.5 (2026-08-14)

### Bug Fixes

- **platform**: Raise hosted inference token ceiling
  ([`9c0ce7a`](https://github.com/ditto-assistant/ditto-subnet/commit/9c0ce7adfe6e01d34f54c115361e7f0582368a07))


## v0.63.4 (2026-08-14)

### Bug Fixes

- **release**: Parallelize artifact authentication
  ([#782](https://github.com/ditto-assistant/ditto-subnet/pull/782),
  [`7d0d05f`](https://github.com/ditto-assistant/ditto-subnet/commit/7d0d05f49899e17373387a881af7d02b1b1a8dc7))


## v0.63.3 (2026-08-14)

### Bug Fixes

- **release**: Build validator on native architectures
  ([#779](https://github.com/ditto-assistant/ditto-subnet/pull/779),
  [`6f8291e`](https://github.com/ditto-assistant/ditto-subnet/commit/6f8291e4f286dd3bea68b42ae449afbc2247744b))


## v0.63.2 (2026-08-14)

### Bug Fixes

- **release**: Build scorer on native architectures
  ([#773](https://github.com/ditto-assistant/ditto-subnet/pull/773),
  [`c0b2958`](https://github.com/ditto-assistant/ditto-subnet/commit/c0b295845429ea6e659e8ad9e89151f7001b6331))


## v0.63.1 (2026-08-14)

### Bug Fixes

- **platform**: Skip completed efficiency audits
  ([#774](https://github.com/ditto-assistant/ditto-subnet/pull/774),
  [`3d2a128`](https://github.com/ditto-assistant/ditto-subnet/commit/3d2a1289341b445e13a091a6d3fe56b5360085d9))


## v0.63.0 (2026-08-14)

### Features

- **platform**: Move upload admission to Go request plane
  ([#766](https://github.com/ditto-assistant/ditto-subnet/pull/766),
  [`9b368e7`](https://github.com/ditto-assistant/ditto-subnet/commit/9b368e7a913d01e9cdd698008442054555b74381))


## v0.62.3 (2026-08-14)

### Bug Fixes

- **platform**: Singleflight validator ledger reads
  ([#772](https://github.com/ditto-assistant/ditto-subnet/pull/772),
  [`914b915`](https://github.com/ditto-assistant/ditto-subnet/commit/914b9151d1755f6d033d4d272336d722fc994946))


## v0.62.2 (2026-08-14)

### Bug Fixes

- **release**: Resume post-release fanout after skips
  ([#770](https://github.com/ditto-assistant/ditto-subnet/pull/770),
  [`9a36ecc`](https://github.com/ditto-assistant/ditto-subnet/commit/9a36ecc26ae6307ddfbac8be3e87e296f05a9676))

- **validator**: Accept private updater checkout isolation
  ([#771](https://github.com/ditto-assistant/ditto-subnet/pull/771),
  [`69f0c49`](https://github.com/ditto-assistant/ditto-subnet/commit/69f0c49598f069cf47683eeed209ad1236aef6d3))


## v0.62.1 (2026-08-14)

### Bug Fixes

- **platform**: Prioritize confirmation policy writes
  ([#767](https://github.com/ditto-assistant/ditto-subnet/pull/767),
  [`8d68b81`](https://github.com/ditto-assistant/ditto-subnet/commit/8d68b81185ecd53f58d6fd84bf724d2d26a933ad))


## v0.62.0 (2026-08-14)

### Bug Fixes

- **platform**: Bound validator ledger evidence reads
  ([#757](https://github.com/ditto-assistant/ditto-subnet/pull/757),
  [`e49bc44`](https://github.com/ditto-assistant/ditto-subnet/commit/e49bc44b9b0926f4dccfa58fde8c9d7634716172))

- **platform**: Stop confirmation polls from saturating API
  ([#756](https://github.com/ditto-assistant/ditto-subnet/pull/756),
  [`9ace1a4`](https://github.com/ditto-assistant/ditto-subnet/commit/9ace1a470dddc20ff442b1b1d296dc6c70bb8cc8))

- **release**: Evaluate release after optional skips
  ([#763](https://github.com/ditto-assistant/ditto-subnet/pull/763),
  [`5608101`](https://github.com/ditto-assistant/ditto-subnet/commit/5608101715abb2519f53c94d52e9f7860d36a31a))

- **release**: Install uv for model relay gate
  ([#761](https://github.com/ditto-assistant/ditto-subnet/pull/761),
  [`3e0579f`](https://github.com/ditto-assistant/ditto-subnet/commit/3e0579f9aa7fc9ebb2ff61ac323b31c4084bdc7e))

- **release**: Reject stale candidates before parallel verification
  ([#753](https://github.com/ditto-assistant/ditto-subnet/pull/753),
  [`c368071`](https://github.com/ditto-assistant/ditto-subnet/commit/c3680718357f095208414b7b632c9d41bbedd89c))

- **release**: Route bottlenecks to 8-core runner
  ([#760](https://github.com/ditto-assistant/ditto-subnet/pull/760),
  [`fb0bb77`](https://github.com/ditto-assistant/ditto-subnet/commit/fb0bb77545c94c57cf942b9722f93d6fbd585547))

- **scoring**: Keep quality primary in efficiency order
  ([#758](https://github.com/ditto-assistant/ditto-subnet/pull/758),
  [`a66b3b0`](https://github.com/ditto-assistant/ditto-subnet/commit/a66b3b0aa65469c639258a0daae15bf7ce05b1ab))

### Chores

- **ci**: Shard Platform pull request checks
  ([#759](https://github.com/ditto-assistant/ditto-subnet/pull/759),
  [`1af548d`](https://github.com/ditto-assistant/ditto-subnet/commit/1af548dd8b47b804eaa3632918d9e26cf7127fad))

- **ci**: Share Platform verification with releases
  ([#765](https://github.com/ditto-assistant/ditto-subnet/pull/765),
  [`6bea621`](https://github.com/ditto-assistant/ditto-subnet/commit/6bea62124c7d958e188260bac9b7b85f4b5f8186))

### Features

- **release**: Prefetch signed validator stack candidates
  ([#754](https://github.com/ditto-assistant/ditto-subnet/pull/754),
  [`99393ba`](https://github.com/ditto-assistant/ditto-subnet/commit/99393bab3cc8cb8f0892e915452131da40286392))


## v0.61.4 (2026-08-14)

### Bug Fixes

- **dittobench**: Unblock LongMem shadow diagnostics
  ([#752](https://github.com/ditto-assistant/ditto-subnet/pull/752),
  [`3f2e288`](https://github.com/ditto-assistant/ditto-subnet/commit/3f2e2883e757d361745856daecc77262bd5a1178))

- **platform**: Narrow the crown-anchor band
  ([#748](https://github.com/ditto-assistant/ditto-subnet/pull/748),
  [`b0370d8`](https://github.com/ditto-assistant/ditto-subnet/commit/b0370d8a017b865104a1d94207b333eee5feac0d))

- **platform**: Publish the KOTH crown anchor
  ([#747](https://github.com/ditto-assistant/ditto-subnet/pull/747),
  [`93c4ac3`](https://github.com/ditto-assistant/ditto-subnet/commit/93c4ac3037981c12378d3505afa32763caf1e9f3))


## v0.61.3 (2026-08-14)

### Bug Fixes

- **release**: Provide validator identity to stack smoke
  ([#750](https://github.com/ditto-assistant/ditto-subnet/pull/750),
  [`421530c`](https://github.com/ditto-assistant/ditto-subnet/commit/421530c563d55e5c3ee42e302c450cea9f719250))

- **release**: Unblock relay and validator stack activation
  ([#751](https://github.com/ditto-assistant/ditto-subnet/pull/751),
  [`02ee2ab`](https://github.com/ditto-assistant/ditto-subnet/commit/02ee2abcd0e11eacb5eb6e8695789b59f4b7a6ef))


## v0.61.2 (2026-08-14)

### Bug Fixes

- **platform**: Admit finalized v9 efficiency cohorts
  ([#744](https://github.com/ditto-assistant/ditto-subnet/pull/744),
  [`9810a17`](https://github.com/ditto-assistant/ditto-subnet/commit/9810a1740dd3aed52671429b1f39c6cb83a43e04))


## v0.61.1 (2026-08-14)

### Bug Fixes

- **platform**: Extract relay artifacts as deploy user
  ([#745](https://github.com/ditto-assistant/ditto-subnet/pull/745),
  [`2ed8042`](https://github.com/ditto-assistant/ditto-subnet/commit/2ed80422a48188bad14d06bcf278514cbf963252))

- **validator**: Bootstrap WSL frozen updater
  ([#743](https://github.com/ditto-assistant/ditto-subnet/pull/743),
  [`e5d593a`](https://github.com/ditto-assistant/ditto-subnet/commit/e5d593a755d9f7d4dc0ba19a9e4ebe6e0a178b04))


## v0.61.0 (2026-08-14)

### Features

- **platform**: Rewrite model relay in Go with binary release pipeline
  ([#742](https://github.com/ditto-assistant/ditto-subnet/pull/742),
  [`bb5b3a3`](https://github.com/ditto-assistant/ditto-subnet/commit/bb5b3a3b97b5ae200477c58c98c10a2323f525f8))


## v0.60.1 (2026-08-14)

### Bug Fixes

- **platform**: Align public emissions with owner-ranked board
  ([#739](https://github.com/ditto-assistant/ditto-subnet/pull/739),
  [`d6bc0f3`](https://github.com/ditto-assistant/ditto-subnet/commit/d6bc0f3fc3b07b2dd57d27fb0c533dcb642c743f))

- **validator**: Preserve one-seed confirmation stderr
  ([#741](https://github.com/ditto-assistant/ditto-subnet/pull/741),
  [`9a877ad`](https://github.com/ditto-assistant/ditto-subnet/commit/9a877ad964d560ec6f48a7e818219a38f8409110))


## v0.60.0 (2026-08-14)

### Bug Fixes

- **validator**: Prevent continual retest resets
  ([#738](https://github.com/ditto-assistant/ditto-subnet/pull/738),
  [`1c356b3`](https://github.com/ditto-assistant/ditto-subnet/commit/1c356b3ef994ef280c00b9a941d405688413b143))

### Chores

- **tests**: Preserve paused continual retest lease
  ([#740](https://github.com/ditto-assistant/ditto-subnet/pull/740),
  [`f131009`](https://github.com/ditto-assistant/ditto-subnet/commit/f131009fa1f08523e7eb25e09e25409c0521a078))

### Features

- **platform**: Add validator issuance pauses
  ([#737](https://github.com/ditto-assistant/ditto-subnet/pull/737),
  [`551f4ee`](https://github.com/ditto-assistant/ditto-subnet/commit/551f4ee9b179a3127f1ed29fcaad510c3e3fc3b6))


## v0.59.1 (2026-08-14)

### Bug Fixes

- **validator**: Stage retest claims to fill idle slots
  ([#736](https://github.com/ditto-assistant/ditto-subnet/pull/736),
  [`1d1557a`](https://github.com/ditto-assistant/ditto-subnet/commit/1d1557ad5744f67303a7552b1eb6a41177a465f7))


## v0.59.0 (2026-08-14)

### Bug Fixes

- **release**: Recover validator stack upgrades
  ([#720](https://github.com/ditto-assistant/ditto-subnet/pull/720),
  [`98c5381`](https://github.com/ditto-assistant/ditto-subnet/commit/98c538103b124cdda431dca226b49ab032867940))

### Features

- **dittobench**: Install bounded LongMem shadow profile
  ([#721](https://github.com/ditto-assistant/ditto-subnet/pull/721),
  [`5525811`](https://github.com/ditto-assistant/ditto-subnet/commit/5525811fb7f151ff600593d54ca7d6bf25e4c9cb))


## v0.58.3 (2026-08-14)

### Bug Fixes

- **backroom**: Bound stuck submission lists
  ([#733](https://github.com/ditto-assistant/ditto-subnet/pull/733),
  [`c3f11a1`](https://github.com/ditto-assistant/ditto-subnet/commit/c3f11a1b9ebf797f4611663a60cd1de33afe5737))

- **platform**: Prevent embedding startup stampedes
  ([#735](https://github.com/ditto-assistant/ditto-subnet/pull/735),
  [`dc7e965`](https://github.com/ditto-assistant/ditto-subnet/commit/dc7e9657adac366af5eb2210307e468853483207))

- **validator**: Bound continual retest failure loops
  ([#734](https://github.com/ditto-assistant/ditto-subnet/pull/734),
  [`e89af4f`](https://github.com/ditto-assistant/ditto-subnet/commit/e89af4fa3756153b42ffd1e249abf8ee7f213b62))


## v0.58.2 (2026-08-14)

### Bug Fixes

- **platform**: Exclude deregistered miners from public crown
  ([#718](https://github.com/ditto-assistant/ditto-subnet/pull/718),
  [`5f9cc44`](https://github.com/ditto-assistant/ditto-subnet/commit/5f9cc44313fdc432d7428a56955c9c847f6e89df))


## v0.58.1 (2026-08-14)

### Bug Fixes

- **dittobench**: Remove validator cloud secret runtime
  ([#716](https://github.com/ditto-assistant/ditto-subnet/pull/716),
  [`1edee93`](https://github.com/ditto-assistant/ditto-subnet/commit/1edee93705ec088bc3cc6b1cd794e5437b76fbfb))

- **platform**: Bound public handler round trips
  ([#711](https://github.com/ditto-assistant/ditto-subnet/pull/711),
  [`abd54cc`](https://github.com/ditto-assistant/ditto-subnet/commit/abd54cc9dcc72ddbb94d9597f3c5cf2f8bf5619b))

- **platform**: Collapse confirmation replay admission
  ([#712](https://github.com/ditto-assistant/ditto-subnet/pull/712),
  [`bbf3df8`](https://github.com/ditto-assistant/ditto-subnet/commit/bbf3df8c19453d063faa4f99b0e7e4add30f4d8e))

- **screener**: Stop quarantining a targeted API-key read as exfiltration
  ([#717](https://github.com/ditto-assistant/ditto-subnet/pull/717),
  [`c6e37f4`](https://github.com/ditto-assistant/ditto-subnet/commit/c6e37f46bd395cf83ddcab888ed92ed8af164086))


## v0.58.0 (2026-08-14)

### Features

- **validator**: Share ceiling-deadlocked crowns
  ([#692](https://github.com/ditto-assistant/ditto-subnet/pull/692),
  [`e165a07`](https://github.com/ditto-assistant/ditto-subnet/commit/e165a0790c121a2edc85e0f3c5dbd22723279172))


## v0.57.0 (2026-08-13)

### Bug Fixes

- **backroom**: Accept null rank on public leaderboard rows
  ([#708](https://github.com/ditto-assistant/ditto-subnet/pull/708),
  [`08df572`](https://github.com/ditto-assistant/ditto-subnet/commit/08df5729fafdb4a8bcb19fa52f851dd8c2e87ffa))

- **dittobench**: Harden validator embedding gateway
  ([#709](https://github.com/ditto-assistant/ditto-subnet/pull/709),
  [`7f4a241`](https://github.com/ditto-assistant/ditto-subnet/commit/7f4a241fb403151d28a2b1896b5ad23e643937dd))

- **platform**: Average run cost over completed leases only
  ([#710](https://github.com/ditto-assistant/ditto-subnet/pull/710),
  [`e04a8e9`](https://github.com/ditto-assistant/ditto-subnet/commit/e04a8e98c953eb511d94ca693d6cbc75b20baf78))

- **platform**: Restore v9 contract retest queue
  ([#703](https://github.com/ditto-assistant/ditto-subnet/pull/703),
  [`0d7f619`](https://github.com/ditto-assistant/ditto-subnet/commit/0d7f6197f5ef3d231e0308f8bc13babdb98c8d10))

### Features

- **dittobench**: Proxy LongMem inference through Platform
  ([#699](https://github.com/ditto-assistant/ditto-subnet/pull/699),
  [`ef68c2d`](https://github.com/ditto-assistant/ditto-subnet/commit/ef68c2d14d48ba4fa773cc4e3e7b37bd830ae92f))

- **platform**: Select LongMemEval by base score
  ([#698](https://github.com/ditto-assistant/ditto-subnet/pull/698),
  [`5cf637d`](https://github.com/ditto-assistant/ditto-subnet/commit/5cf637d0e781954215f0f2ff745c9448958dc0ba))

- **validator**: Isolate LongMem execution capacity
  ([#700](https://github.com/ditto-assistant/ditto-subnet/pull/700),
  [`11c16e6`](https://github.com/ditto-assistant/ditto-subnet/commit/11c16e616d4bcef6d43d70865cb7e2fed27f0172))


## v0.56.4 (2026-08-13)

### Bug Fixes

- **platform**: Suppress exhausted rollout tail
  ([#706](https://github.com/ditto-assistant/ditto-subnet/pull/706),
  [`ef888c7`](https://github.com/ditto-assistant/ditto-subnet/commit/ef888c7e69ca1913b7f82bb1d99a13be0b81f5f7))


## v0.56.3 (2026-08-13)

### Bug Fixes

- **platform**: Honor coherent source scorer identity
  ([#705](https://github.com/ditto-assistant/ditto-subnet/pull/705),
  [`6799e06`](https://github.com/ditto-assistant/ditto-subnet/commit/6799e06b5c02a201389373486178f0275c5eb815))


## v0.56.2 (2026-08-13)

### Bug Fixes

- **platform**: Load relay env from monorepo root
  ([#702](https://github.com/ditto-assistant/ditto-subnet/pull/702),
  [`c70955e`](https://github.com/ditto-assistant/ditto-subnet/commit/c70955e79326ab1aa41ee83b94c9df8c77706053))

- **release**: Classify stale runs as superseded
  ([#697](https://github.com/ditto-assistant/ditto-subnet/pull/697),
  [`3eb941f`](https://github.com/ditto-assistant/ditto-subnet/commit/3eb941f0106950d0ccc03259bfd12925d8a15b8f))


## v0.56.1 (2026-08-13)

### Bug Fixes

- **platform**: Bound public activity queries
  ([#694](https://github.com/ditto-assistant/ditto-subnet/pull/694),
  [`65af5f8`](https://github.com/ditto-assistant/ditto-subnet/commit/65af5f8305b92cbfdd602c934f567924237f8721))

- **platform**: Serialize dispatch and bound nonce cleanup
  ([#693](https://github.com/ditto-assistant/ditto-subnet/pull/693),
  [`870d12f`](https://github.com/ditto-assistant/ditto-subnet/commit/870d12fcdd8b891e076796d2e81619698772e203))

- **validator**: Recover stalled scorer infrastructure
  ([#695](https://github.com/ditto-assistant/ditto-subnet/pull/695),
  [`c0b4b58`](https://github.com/ditto-assistant/ditto-subnet/commit/c0b4b58362bca40ef31010d1610142ebe4b28e91))


## v0.56.0 (2026-08-13)

### Bug Fixes

- **backroom**: Return whole source manifests and report MCP paging
  ([#669](https://github.com/ditto-assistant/ditto-subnet/pull/669),
  [`e939520`](https://github.com/ditto-assistant/ditto-subnet/commit/e93952050bfa7a8dfd7b01df058d68f161123165))

- **platform**: Keep ranked rows above alternate sorts
  ([#691](https://github.com/ditto-assistant/ditto-subnet/pull/691),
  [`30cff0e`](https://github.com/ditto-assistant/ditto-subnet/commit/30cff0e3e6992d8fd155da2dfbaa8da05eaeecbb))

### Features

- **backroom**: Control submission deposit address
  ([#685](https://github.com/ditto-assistant/ditto-subnet/pull/685),
  [`bd2381b`](https://github.com/ditto-assistant/ditto-subnet/commit/bd2381b029f1e0b53e39a885d50062766b980053))


## v0.55.0 (2026-08-13)

### Chores

- **agent**: Add W&B API operations skill
  ([#680](https://github.com/ditto-assistant/ditto-subnet/pull/680),
  [`2f95c51`](https://github.com/ditto-assistant/ditto-subnet/commit/2f95c51aa22319882b07ac91425daa4e421450f4))

- **platform**: Stop fork PRs failing a migration check that passed
  ([#684](https://github.com/ditto-assistant/ditto-subnet/pull/684),
  [`291fe6c`](https://github.com/ditto-assistant/ditto-subnet/commit/291fe6ca5466a33a3f0bb8aa35b4cb5dd796a810))

### Features

- **scoring**: Add retest-aware bounded v9 efficiency ranking
  ([#675](https://github.com/ditto-assistant/ditto-subnet/pull/675),
  [`6c13112`](https://github.com/ditto-assistant/ditto-subnet/commit/6c1311244bf1bd933694fe9444e586fd677b3a29))


## v0.54.0 (2026-08-13)

### Bug Fixes

- **ci**: Restore GitHub-hosted release runners
  ([`751c56b`](https://github.com/ditto-assistant/ditto-subnet/commit/751c56b2549a18ad152dd66b471c5c0ca9a15e84))

- **platform**: Exclude stock starter-kit files from anti-copy fingerprints
  ([#659](https://github.com/ditto-assistant/ditto-subnet/pull/659),
  [`2e6548d`](https://github.com/ditto-assistant/ditto-subnet/commit/2e6548d9e3050c8a3286fa2fe878b74f4b37b8fd))

- **platform**: Make a held KOTH crown visually obvious on the board
  ([#674](https://github.com/ditto-assistant/ditto-subnet/pull/674),
  [`760517d`](https://github.com/ditto-assistant/ditto-subnet/commit/760517d35d83b81d258328c91b19d9edbb41c2ad))

- **platform**: Make the review queue return the review queue
  ([#678](https://github.com/ditto-assistant/ditto-subnet/pull/678),
  [`14b6dee`](https://github.com/ditto-assistant/ditto-subnet/commit/14b6dee1848d9138946bdcd9dfe91d4e749d7689))

- **platform**: Name the earliest source in a copy hold, not the nearest
  ([#676](https://github.com/ditto-assistant/ditto-subnet/pull/676),
  [`4a9b154`](https://github.com/ditto-assistant/ditto-subnet/commit/4a9b15498e1d5566d2f34f6890496365cb603772))

- **validator**: Pay v9 scores before confirmation enforce
  ([`ef67948`](https://github.com/ditto-assistant/ditto-subnet/commit/ef679489fbdf26f2283350a5bb2ecb489f7aff5a))

- **validator**: Prove source scorer release identity
  ([#673](https://github.com/ditto-assistant/ditto-subnet/pull/673),
  [`27eb11c`](https://github.com/ditto-assistant/ditto-subnet/commit/27eb11c15f1f64e2f72a1b4a11b62abd519968bf))

### Features

- **platform**: Add a no-source-review queue policy mode
  ([#665](https://github.com/ditto-assistant/ditto-subnet/pull/665),
  [`e78b5ba`](https://github.com/ditto-assistant/ditto-subnet/commit/e78b5ba6bb578c80344da1bcfe267e1d2bb0715c))

- **platform**: Search screened source in one request
  ([#677](https://github.com/ditto-assistant/ditto-subnet/pull/677),
  [`e228c3c`](https://github.com/ditto-assistant/ditto-subnet/commit/e228c3c2ef27aeb4015cae6a7cdad7436e7b72bd))


## v0.53.23 (2026-08-13)

### Bug Fixes

- **platform**: Stop holding miners for source the subnet published
  ([#670](https://github.com/ditto-assistant/ditto-subnet/pull/670),
  [`4dc47b8`](https://github.com/ditto-assistant/ditto-subnet/commit/4dc47b82c989f950e83f0d206b896950b8600fc1))


## v0.53.22 (2026-08-13)

### Bug Fixes

- **platform**: Activate rollout on frozen priority cohort
  ([#672](https://github.com/ditto-assistant/ditto-subnet/pull/672),
  [`33cbf8d`](https://github.com/ditto-assistant/ditto-subnet/commit/33cbf8d043ddb21a5f8f26d2252833ac94e3dced))


## v0.53.21 (2026-08-13)

### Bug Fixes

- **platform**: Make direct embeddings primary
  ([#671](https://github.com/ditto-assistant/ditto-subnet/pull/671),
  [`c1693aa`](https://github.com/ditto-assistant/ditto-subnet/commit/c1693aab2168cb494c7572b46b2a083449330076))


## v0.53.20 (2026-08-13)

### Bug Fixes

- **platform**: Add direct embedding gateway fallback
  ([`83aa356`](https://github.com/ditto-assistant/ditto-subnet/commit/83aa3560d1614cd45a46e07d8066458347db5540))


## v0.53.19 (2026-08-12)

### Bug Fixes

- **dittobench**: Retry hosted embedding preflight
  ([#667](https://github.com/ditto-assistant/ditto-subnet/pull/667),
  [`806c1cc`](https://github.com/ditto-assistant/ditto-subnet/commit/806c1cc36b098818cf76ca72b5fce0528c46e438))


## v0.53.18 (2026-08-12)

### Bug Fixes

- **dittobench**: Wait out embedding provider throttle
  ([#666](https://github.com/ditto-assistant/ditto-subnet/pull/666),
  [`3bdf424`](https://github.com/ditto-assistant/ditto-subnet/commit/3bdf424d1d8049fa25839523c95bd6ce30ac3d69))


## v0.53.17 (2026-08-12)

### Bug Fixes

- **platform**: Preserve embedding provider backpressure
  ([#661](https://github.com/ditto-assistant/ditto-subnet/pull/661),
  [`ef6e638`](https://github.com/ditto-assistant/ditto-subnet/commit/ef6e638affce64859c15f1968431b41e9aab85a6))


## v0.53.16 (2026-08-12)

### Bug Fixes

- **dittobench**: Serve versioned practice datasets
  ([#663](https://github.com/ditto-assistant/ditto-subnet/pull/663),
  [`a9c589d`](https://github.com/ditto-assistant/ditto-subnet/commit/a9c589dd6dd95f12bd4f96cdf030d21e7cbc4e4e))

- **validator**: Follow active benchmark authority
  ([#662](https://github.com/ditto-assistant/ditto-subnet/pull/662),
  [`462b7e7`](https://github.com/ditto-assistant/ditto-subnet/commit/462b7e7116bcd3c2e5b66d40d9a99682c9439ff3))


## v0.53.15 (2026-08-12)

### Bug Fixes

- **platform**: Prioritize frozen rollout cohort
  ([#658](https://github.com/ditto-assistant/ditto-subnet/pull/658),
  [`e4d3f4d`](https://github.com/ditto-assistant/ditto-subnet/commit/e4d3f4d623a57c8016dab0002b71ab7f821ec03b))


## v0.53.14 (2026-08-12)

### Bug Fixes

- **dittobench**: Prove v9 zero-model runs
  ([#655](https://github.com/ditto-assistant/ditto-subnet/pull/655),
  [`f3caa9a`](https://github.com/ditto-assistant/ditto-subnet/commit/f3caa9a6f240b6546cf188b4b87ec72a799bc132))

- **platform**: Let completed v9 failures yield authority
  ([#656](https://github.com/ditto-assistant/ditto-subnet/pull/656),
  [`b429102`](https://github.com/ditto-assistant/ditto-subnet/commit/b4291023a372c99641f9dc5704ad19c5ff1b41d8))


## v0.53.13 (2026-08-12)

### Bug Fixes

- **platform**: Fill v9 contract repair slots
  ([#654](https://github.com/ditto-assistant/ditto-subnet/pull/654),
  [`781c95b`](https://github.com/ditto-assistant/ditto-subnet/commit/781c95bc9050b57202863e76d09cc91c3428c545))

- **screener**: Clean up Targon build rentals
  ([#649](https://github.com/ditto-assistant/ditto-subnet/pull/649),
  [`5097b1a`](https://github.com/ditto-assistant/ditto-subnet/commit/5097b1ad1c51366e2d416800fb7d33c10bcee792))


## v0.53.12 (2026-08-12)

### Bug Fixes

- **platform**: Requeue failed v9 score repairs
  ([#653](https://github.com/ditto-assistant/ditto-subnet/pull/653),
  [`2280bfd`](https://github.com/ditto-assistant/ditto-subnet/commit/2280bfda9088e94e768ec7a25917dda52519ce45))


## v0.53.11 (2026-08-12)

### Bug Fixes

- **platform**: Gate every v9 rollout lane
  ([#652](https://github.com/ditto-assistant/ditto-subnet/pull/652),
  [`cb45e86`](https://github.com/ditto-assistant/ditto-subnet/commit/cb45e86e7e1980e1d07ed6b8cef7763181c43537))


## v0.53.10 (2026-08-12)

### Bug Fixes

- **dittobench**: Preserve v9 attribution order
  ([`6402642`](https://github.com/ditto-assistant/ditto-subnet/commit/6402642061b476d029aeca6ce85f332cae79cffd))


## v0.53.9 (2026-08-12)

### Bug Fixes

- **platform**: Require tail-safe v9 scorers
  ([`fdb1132`](https://github.com/ditto-assistant/ditto-subnet/commit/fdb113222b358b4bc87327b8948eef74cad7049d))


## v0.53.8 (2026-08-12)

### Bug Fixes

- **dittobench**: Exclude unfinished v9 attribution tails
  ([#648](https://github.com/ditto-assistant/ditto-subnet/pull/648),
  [`87b9869`](https://github.com/ditto-assistant/ditto-subnet/commit/87b98690120ef921ee7087d3efc09450249b84ab))


## v0.53.7 (2026-08-12)

### Bug Fixes

- **platform**: Require generation-bound v9 scorers
  ([#647](https://github.com/ditto-assistant/ditto-subnet/pull/647),
  [`ad1a55c`](https://github.com/ditto-assistant/ditto-subnet/commit/ad1a55c4addd5a1d9d4b39878d2d85ca96be1657))


## v0.53.6 (2026-08-12)

### Bug Fixes

- **dittobench**: Bind v9 attribution to case generations
  ([#646](https://github.com/ditto-assistant/ditto-subnet/pull/646),
  [`76003c1`](https://github.com/ditto-assistant/ditto-subnet/commit/76003c173ed3e90d54eedbea00600d98516584f9))

- **platform**: Show v8 and v9 memory timeline
  ([#645](https://github.com/ditto-assistant/ditto-subnet/pull/645),
  [`fb922f2`](https://github.com/ditto-assistant/ditto-subnet/commit/fb922f26bc457b96168f0970a2210021e99d4723))

- **platform-dashboard**: Compact operations workspace
  ([#644](https://github.com/ditto-assistant/ditto-subnet/pull/644),
  [`5633557`](https://github.com/ditto-assistant/ditto-subnet/commit/5633557aaebe967022482accc0c2c1aa951f77cf))


## v0.53.5 (2026-08-12)

### Bug Fixes

- **dittobench**: Keep v9 attribution windows open
  ([#641](https://github.com/ditto-assistant/ditto-subnet/pull/641),
  [`84fa379`](https://github.com/ditto-assistant/ditto-subnet/commit/84fa379907cc01fbdeb183e5b88114d02e00a9f0))

- **platform**: Require complete v9 attribution
  ([#642](https://github.com/ditto-assistant/ditto-subnet/pull/642),
  [`bd0bdb8`](https://github.com/ditto-assistant/ditto-subnet/commit/bd0bdb8f8f1d1b47b5b2694cbbc62cccfe4ce787))


## v0.53.4 (2026-08-12)

### Bug Fixes

- **platform**: Bind v9 retests to the v9 era
  ([#640](https://github.com/ditto-assistant/ditto-subnet/pull/640),
  [`422bf22`](https://github.com/ditto-assistant/ditto-subnet/commit/422bf225da3eb1cdbe2f9385b78b295f45159b4e))


## v0.53.3 (2026-08-12)

### Bug Fixes

- **platform**: Retry defective v9 attribution evidence
  ([#639](https://github.com/ditto-assistant/ditto-subnet/pull/639),
  [`973affd`](https://github.com/ditto-assistant/ditto-subnet/commit/973affd482b715165d3b00887aec66db34cdd7f8))


## v0.53.2 (2026-08-11)

### Bug Fixes

- **dittobench**: Settle v9 case attribution
  ([#637](https://github.com/ditto-assistant/ditto-subnet/pull/637),
  [`782a641`](https://github.com/ditto-assistant/ditto-subnet/commit/782a6414b5547b8d410225c6e5988ec7e25c785a))

- **platform**: Require the repaired v9 scorer
  ([#636](https://github.com/ditto-assistant/ditto-subnet/pull/636),
  [`95131df`](https://github.com/ditto-assistant/ditto-subnet/commit/95131dfa194876e1701a7b333460df49e9ef19af))


## v0.53.1 (2026-08-11)

### Bug Fixes

- **dittobench**: Preserve zero v9 score evidence
  ([#633](https://github.com/ditto-assistant/ditto-subnet/pull/633),
  [`c2f3b07`](https://github.com/ditto-assistant/ditto-subnet/commit/c2f3b07e9ca9897358e3f93e6adac0bba0082aaf))

- **platform**: Release ATH holds stranded by a reopened copy review
  ([#634](https://github.com/ditto-assistant/ditto-subnet/pull/634),
  [`f21fa75`](https://github.com/ditto-assistant/ditto-subnet/commit/f21fa754215d5949f2f23f0213330f456b97f8af))

- **screener**: Harden Targon build fallback
  ([#635](https://github.com/ditto-assistant/ditto-subnet/pull/635),
  [`f8544bb`](https://github.com/ditto-assistant/ditto-subnet/commit/f8544bbe2223ed78dc743041fea9fb6db219766d))


## v0.53.0 (2026-08-11)

### Bug Fixes

- **backroom**: Distinguish rollout membership from scoring
  ([#631](https://github.com/ditto-assistant/ditto-subnet/pull/631),
  [`09f1782`](https://github.com/ditto-assistant/ditto-subnet/commit/09f1782d367bf65e82e229c1d1510d8675f7a33c))

- **backroom**: Surface rollout target reviews
  ([#627](https://github.com/ditto-assistant/ditto-subnet/pull/627),
  [`438aa9d`](https://github.com/ditto-assistant/ditto-subnet/commit/438aa9d355e1bfbf58d1cbdea473d18b17df130c))

- **platform**: Keep deferred health failures retryable
  ([#629](https://github.com/ditto-assistant/ditto-subnet/pull/629),
  [`2515fc3`](https://github.com/ditto-assistant/ditto-subnet/commit/2515fc307d267622d29d24659fa892e433f5c964))

- **platform**: Repair held v9 score gates
  ([#632](https://github.com/ditto-assistant/ditto-subnet/pull/632),
  [`18955a1`](https://github.com/ditto-assistant/ditto-subnet/commit/18955a179059631025636d7a72381b672241a35a))

### Features

- **backroom**: Batch recover stuck validation work
  ([#628](https://github.com/ditto-assistant/ditto-subnet/pull/628),
  [`815ad29`](https://github.com/ditto-assistant/ditto-subnet/commit/815ad29ee6234c94f2b50470ef58b94c63f405e4))


## v0.52.1 (2026-08-11)

### Bug Fixes

- **platform**: Dispatch v9 contract retests during rollout
  ([#625](https://github.com/ditto-assistant/ditto-subnet/pull/625),
  [`5959c9c`](https://github.com/ditto-assistant/ditto-subnet/commit/5959c9c5d390d6b7ff17b4452ca43cd94dd510ec))

- **platform**: Reserve concurrent rollout lane positions
  ([#624](https://github.com/ditto-assistant/ditto-subnet/pull/624),
  [`0e197ab`](https://github.com/ditto-assistant/ditto-subnet/commit/0e197abda2daf46c12395bd16a954727d2cf0800))


## v0.52.0 (2026-08-11)

### Bug Fixes

- **dittobench**: Enforce v9 semantic evidence
  ([#621](https://github.com/ditto-assistant/ditto-subnet/pull/621),
  [`b0941c7`](https://github.com/ditto-assistant/ditto-subnet/commit/b0941c711f8e11f3e49f7cc28339dbfea3c158fc))

- **platform**: Gate v9 authority on semantic evidence
  ([#617](https://github.com/ditto-assistant/ditto-subnet/pull/617),
  [`b300619`](https://github.com/ditto-assistant/ditto-subnet/commit/b30061926d41a53c35e5fb33cdb0d88ab8f37de6))

- **platform**: Queue authoritative v9 score retests
  ([#622](https://github.com/ditto-assistant/ditto-subnet/pull/622),
  [`3c28d54`](https://github.com/ditto-assistant/ditto-subnet/commit/3c28d54633bad416e6eb1cdd9c528ef4d3091699))

- **screener**: Give Targon builds a real timeout
  ([#620](https://github.com/ditto-assistant/ditto-subnet/pull/620),
  [`5360d55`](https://github.com/ditto-assistant/ditto-subnet/commit/5360d55f1dbbb39f610f8d31a22b6ec6277db624))

### Features

- Add Backroom submission triage skill
  ([#616](https://github.com/ditto-assistant/ditto-subnet/pull/616),
  [`7682298`](https://github.com/ditto-assistant/ditto-subnet/commit/76822985a21eaa9e59e06158dbe048a919d794f8))

- **platform**: Show Targon submission builds
  ([#618](https://github.com/ditto-assistant/ditto-subnet/pull/618),
  [`49c7e2a`](https://github.com/ditto-assistant/ditto-subnet/commit/49c7e2a942d6b1f0f88825e354e4304aad9ab294))

- **screener**: Control L3 review independently
  ([#619](https://github.com/ditto-assistant/ditto-subnet/pull/619),
  [`d442555`](https://github.com/ditto-assistant/ditto-subnet/commit/d442555b76ae47c247f7e7ffff552c6f16d7e52b))


## v0.51.7 (2026-08-11)

### Bug Fixes

- **dittobench**: Persist v9 private projections
  ([#615](https://github.com/ditto-assistant/ditto-subnet/pull/615),
  [`0beb2c8`](https://github.com/ditto-assistant/ditto-subnet/commit/0beb2c8bfd61ccb980461e618621048b343bbba1))


## v0.51.6 (2026-08-11)

### Bug Fixes

- **platform**: Unblock v8 v9 inference grants
  ([#614](https://github.com/ditto-assistant/ditto-subnet/pull/614),
  [`775a4af`](https://github.com/ditto-assistant/ditto-subnet/commit/775a4af47eea30cdde08e724ec66fb032dbb3524))


## v0.51.5 (2026-08-11)

### Bug Fixes

- **platform**: Make v9 rollout preflight truthful
  ([#613](https://github.com/ditto-assistant/ditto-subnet/pull/613),
  [`ee967a6`](https://github.com/ditto-assistant/ditto-subnet/commit/ee967a642b0dc362067bfd5d17e564f4472f23d4))


## v0.51.4 (2026-08-11)

### Bug Fixes

- **dittobench**: Inherit v9 execution boundaries
  ([#612](https://github.com/ditto-assistant/ditto-subnet/pull/612),
  [`34d4fa7`](https://github.com/ditto-assistant/ditto-subnet/commit/34d4fa74bc2737c4d07ddbc0f2d56ca797054c62))


## v0.51.3 (2026-08-11)

### Bug Fixes

- **dittobench**: Restore versioned platform embeddings
  ([#610](https://github.com/ditto-assistant/ditto-subnet/pull/610),
  [`59be721`](https://github.com/ditto-assistant/ditto-subnet/commit/59be721fae127aada5ec332d2a888a3cd59e2baf))


## v0.51.2 (2026-08-11)

### Bug Fixes

- **dittobench**: Preserve v8 tool observation
  ([#607](https://github.com/ditto-assistant/ditto-subnet/pull/607),
  [`d7cd56b`](https://github.com/ditto-assistant/ditto-subnet/commit/d7cd56b9322f7762b7920f4a8e5df23b924c3ff4))

- **release**: Serialize Targon builder rollout
  ([`81cf41e`](https://github.com/ditto-assistant/ditto-subnet/commit/81cf41e5b4ecbfe913ee769c065c33d735f8c18f))


## v0.51.1 (2026-08-11)

### Bug Fixes

- **platform**: Install remote build protocol
  ([#609](https://github.com/ditto-assistant/ditto-subnet/pull/609),
  [`09ce1f9`](https://github.com/ditto-assistant/ditto-subnet/commit/09ce1f961c5c10256bfb63b49282b3a5b1b2020c))


## v0.51.0 (2026-08-11)

### Features

- **screener**: Build miner submissions on Targon
  ([#608](https://github.com/ditto-assistant/ditto-subnet/pull/608),
  [`a52462f`](https://github.com/ditto-assistant/ditto-subnet/commit/a52462f34e150d9ed08c9d5655314787b216836e))


## v0.50.1 (2026-08-11)

### Bug Fixes

- **platform**: Ship benchmark v9 rollout contract
  ([#606](https://github.com/ditto-assistant/ditto-subnet/pull/606),
  [`626521a`](https://github.com/ditto-assistant/ditto-subnet/commit/626521a66a21d7f8f7634c2b2fd788bf64a17113))


## v0.50.0 (2026-08-10)

### Features

- **dittobench**: Add one-command v9 practice
  ([#605](https://github.com/ditto-assistant/ditto-subnet/pull/605),
  [`08dd75d`](https://github.com/ditto-assistant/ditto-subnet/commit/08dd75db09bef9cf90b36630d67c901a18334b7b))


## v0.49.2 (2026-08-10)

### Bug Fixes

- **dittobench**: Advertise executable bench v9
  ([#601](https://github.com/ditto-assistant/ditto-subnet/pull/601),
  [`daee4eb`](https://github.com/ditto-assistant/ditto-subnet/commit/daee4eb7c1e86b41b08641fe6231249523f9b043))

- **platform**: Ship self-contained relay releases
  ([#602](https://github.com/ditto-assistant/ditto-subnet/pull/602),
  [`778a2c3`](https://github.com/ditto-assistant/ditto-subnet/commit/778a2c3581d639028ca9df5e2180c802cc6d3c5d))


## v0.49.1 (2026-08-10)

### Bug Fixes

- **backroom**: Bind OAuth KV before Vite build
  ([#598](https://github.com/ditto-assistant/ditto-subnet/pull/598),
  [`cdde10e`](https://github.com/ditto-assistant/ditto-subnet/commit/cdde10efaefe6f707fbebd826f970767b870cb7a))

- **infra**: Permit autoscaler MIG handoff
  ([#597](https://github.com/ditto-assistant/ditto-subnet/pull/597),
  [`79428c6`](https://github.com/ditto-assistant/ditto-subnet/commit/79428c6ea426a1e4606604f025f3ccd828aacd04))


## v0.49.0 (2026-08-10)

### Bug Fixes

- **datagen**: Vary and floor the v9 scored family mix
  ([#577](https://github.com/ditto-assistant/ditto-subnet/pull/577),
  [`0b6d7e7`](https://github.com/ditto-assistant/ditto-subnet/commit/0b6d7e7968dc12faf10e52705917cf899500d793))

- **dittobench**: Keep adaptive ablations fail closed
  ([#589](https://github.com/ditto-assistant/ditto-subnet/pull/589),
  [`99f5c2d`](https://github.com/ditto-assistant/ditto-subnet/commit/99f5c2da92fa5b5628bad59536255a3b36a46169))

- **dittobench**: Keep zero-inference runs out of no-fault retries
  ([#574](https://github.com/ditto-assistant/ditto-subnet/pull/574),
  [`6327e39`](https://github.com/ditto-assistant/ditto-subnet/commit/6327e3971a8bf8effe153b216ab090818aeb83fc))

- **grade**: Harden canned-answer scoring for v9
  ([#578](https://github.com/ditto-assistant/ditto-subnet/pull/578),
  [`3421271`](https://github.com/ditto-assistant/ditto-subnet/commit/342127112311478afc6bc10a34b961cca0446904))

- **infra**: Grant autoscaler read for updates
  ([#596](https://github.com/ditto-assistant/ditto-subnet/pull/596),
  [`448e4a7`](https://github.com/ditto-assistant/ditto-subnet/commit/448e4a7b822fa6cbb5ee9f5a38c72706ef74c5da))

- **screener**: Require causal reachability for malicious preflight
  ([#575](https://github.com/ditto-assistant/ditto-subnet/pull/575),
  [`c18518f`](https://github.com/ditto-assistant/ditto-subnet/commit/c18518feaf3469b8dbbb534be4a23d339803c486))

- **screener**: Require causal role proof for benchmark findings
  ([#576](https://github.com/ditto-assistant/ditto-subnet/pull/576),
  [`cb6d968`](https://github.com/ditto-assistant/ditto-subnet/commit/cb6d968127b5d6fe6c38e6f43bf6593ea5887f24))

### Features

- **dittobench**: Add bounded v9 LongMemEval confirmation
  ([#581](https://github.com/ditto-assistant/ditto-subnet/pull/581),
  [`a4ff6ca`](https://github.com/ditto-assistant/ditto-subnet/commit/a4ff6cae7acc17d36a5cbcfe6049bc452c0b34dd))

- **dittobench**: Add v9 trusted inference and embedding ablations
  ([#582](https://github.com/ditto-assistant/ditto-subnet/pull/582),
  [`e2b7b14`](https://github.com/ditto-assistant/ditto-subnet/commit/e2b7b140ef18c81209e7a0e032a715a8cd82bdb6))

- **dittobench**: Blind v9 harness metadata
  ([#579](https://github.com/ditto-assistant/ditto-subnet/pull/579),
  [`c934abe`](https://github.com/ditto-assistant/ditto-subnet/commit/c934abea408887ff0dce8d1d9dbf1ac339ad569d))

- **dittobench**: Publish v9 model, tool, and reasoning gates
  ([#580](https://github.com/ditto-assistant/ditto-subnet/pull/580),
  [`c7b0f27`](https://github.com/ditto-assistant/ditto-subnet/commit/c7b0f274455c6e7ab23fcd552e0c21260a7b43fd))

- **dittobench**: Run bounded v9 top-N confirmation
  ([#583](https://github.com/ditto-assistant/ditto-subnet/pull/583),
  [`e19d3b4`](https://github.com/ditto-assistant/ditto-subnet/commit/e19d3b4b09b55069eef77a7b036aa6e033b72481))


## v0.48.6 (2026-08-10)

### Bug Fixes

- **screener**: Deploy checkout as owner
  ([#595](https://github.com/ditto-assistant/ditto-subnet/pull/595),
  [`2341743`](https://github.com/ditto-assistant/ditto-subnet/commit/2341743f96f23d755f23d51644a1c7e78623e113))


## v0.48.5 (2026-08-10)

### Bug Fixes

- **infra**: Permit MIG autoscaler read
  ([#592](https://github.com/ditto-assistant/ditto-subnet/pull/592),
  [`5e2bfb1`](https://github.com/ditto-assistant/ditto-subnet/commit/5e2bfb1ba259d87e2b8ca9b0bcef7ef6b77d6f60))

- **infra**: Separate autoscaler list binding
  ([#593](https://github.com/ditto-assistant/ditto-subnet/pull/593),
  [`2c27048`](https://github.com/ditto-assistant/ditto-subnet/commit/2c27048e1251a0b10f4325bb2c60ec6268914062))

- **infra**: Use valid MIG permissions
  ([#590](https://github.com/ditto-assistant/ditto-subnet/pull/590),
  [`20f9c7e`](https://github.com/ditto-assistant/ditto-subnet/commit/20f9c7eebd090527116afa607409b1f462d8ff47))

- **platform**: Inject controller bearer
  ([#591](https://github.com/ditto-assistant/ditto-subnet/pull/591),
  [`8ab4c4b`](https://github.com/ditto-assistant/ditto-subnet/commit/8ab4c4b9bf394e3e0f505d5c738e9c1dbba92498))

- **screener**: Hand off autoscaler during resize
  ([#594](https://github.com/ditto-assistant/ditto-subnet/pull/594),
  [`22825a7`](https://github.com/ditto-assistant/ditto-subnet/commit/22825a7836c9ddbb883fe00ef3e2f9ccdbfe8a82))


## v0.48.4 (2026-08-10)

### Bug Fixes

- **screener**: Activate Targon v3 controller
  ([#588](https://github.com/ditto-assistant/ditto-subnet/pull/588),
  [`849b7a9`](https://github.com/ditto-assistant/ditto-subnet/commit/849b7a97385e8620b7d8dafe984862c839f4b26e))


## v0.48.3 (2026-08-10)

### Bug Fixes

- **release**: Bridge frozen validator updaters
  ([#587](https://github.com/ditto-assistant/ditto-subnet/pull/587),
  [`1d56aae`](https://github.com/ditto-assistant/ditto-subnet/commit/1d56aae26a6153f7fdb094cc23700a44dcd96762))


## v0.48.2 (2026-08-10)

### Bug Fixes

- **release**: Publish Docker-compatible runtime indexes
  ([#586](https://github.com/ditto-assistant/ditto-subnet/pull/586),
  [`aca43fc`](https://github.com/ditto-assistant/ditto-subnet/commit/aca43fca9d43f9bccd67d1dfe118476474d22f6d))


## v0.48.1 (2026-08-10)

### Bug Fixes

- Preserve frozen updater release compatibility
  ([#553](https://github.com/ditto-assistant/ditto-subnet/pull/553),
  [`e19daf5`](https://github.com/ditto-assistant/ditto-subnet/commit/e19daf5daeae28c7014baa9d55065eb9be83dc0c))


## v0.48.0 (2026-08-09)

### Features

- **dittobench**: Add local v8 rehearsal command
  ([#585](https://github.com/ditto-assistant/ditto-subnet/pull/585),
  [`c63093c`](https://github.com/ditto-assistant/ditto-subnet/commit/c63093c5221f2b34ce717aa9ab0425488b55f279))


## v0.47.0 (2026-08-09)

### Chores

- **deps**: Bump pnpm/action-setup from 6.0.9 to 6.0.10 in the actions group
  ([#565](https://github.com/ditto-assistant/ditto-subnet/pull/565),
  [`76eb1ed`](https://github.com/ditto-assistant/ditto-subnet/commit/76eb1ed8bece98244cb1f0c010c7a1184df82e3d))

- **deps-dev**: Bump oxlint from 1.76.0 to 1.77.0 in /apps/platform/dashboard
  ([#564](https://github.com/ditto-assistant/ditto-subnet/pull/564),
  [`3de5acd`](https://github.com/ditto-assistant/ditto-subnet/commit/3de5acdab7a20d4c74f43d6fde6a764d679bc8b9))

### Features

- **backroom**: Ship the MCP agent-access page
  ([#572](https://github.com/ditto-assistant/ditto-subnet/pull/572),
  [`9c7cad5`](https://github.com/ditto-assistant/ditto-subnet/commit/9c7cad54899fca4f0d3003cbce7d4ea46bf52ada))


## v0.46.0 (2026-08-08)

### Bug Fixes

- **infra**: Make the ansible converge runnable as documented
  ([#567](https://github.com/ditto-assistant/ditto-subnet/pull/567),
  [`61695e2`](https://github.com/ditto-assistant/ditto-subnet/commit/61695e293b5167f666ca50816b5653b5bf040138))

- **infra**: Pin the compose project and stop reading a secret that does not exist
  ([#568](https://github.com/ditto-assistant/ditto-subnet/pull/568),
  [`5a347c9`](https://github.com/ditto-assistant/ditto-subnet/commit/5a347c90956ababc2029a32a8006e5cc27969ca4))

- **platform**: Reject a half-provisioned checkout before deploying
  ([#569](https://github.com/ditto-assistant/ditto-subnet/pull/569),
  [`b1284a4`](https://github.com/ditto-assistant/ditto-subnet/commit/b1284a4e7a67f9df1a55c2f388f7ad7819bda0c2))

### Features

- **platform**: Operator-controlled emission burn, and port the SN118 Backroom MCP
  ([#571](https://github.com/ditto-assistant/ditto-subnet/pull/571),
  [`b0f6ee8`](https://github.com/ditto-assistant/ditto-subnet/commit/b0f6ee814fe6137dba25ef61f016e2f107a82d9a))


## v0.45.4 (2026-08-07)

### Bug Fixes

- **release**: Mint datagen smoke token in auth action
  ([#552](https://github.com/ditto-assistant/ditto-subnet/pull/552),
  [`241c5cc`](https://github.com/ditto-assistant/ditto-subnet/commit/241c5ccaabba2d224624073d968bc3592c1ce473))


## v0.45.3 (2026-08-07)

### Bug Fixes

- **dittobench**: Restore the hosted v8 practice endpoint
  ([#555](https://github.com/ditto-assistant/ditto-subnet/pull/555),
  [`a71c940`](https://github.com/ditto-assistant/ditto-subnet/commit/a71c9403970b68ed6ed5304200a1a12d13510b0c))

- **platform**: Anchor the KOTH crown on the lineage, not the submission
  ([#561](https://github.com/ditto-assistant/ditto-subnet/pull/561),
  [`ab8f7c9`](https://github.com/ditto-assistant/ditto-subnet/commit/ab8f7c90046d5a2596f8ef7ff7329244e9ff0791))

- **platform**: Keep emission catch-up running between waves
  ([#554](https://github.com/ditto-assistant/ditto-subnet/pull/554),
  [`2a33637`](https://github.com/ditto-assistant/ditto-subnet/commit/2a336376e19123e0148050c335c79ef962c2e17f))

- **platform**: Preflight the monorepo checkout before deploying
  ([#556](https://github.com/ditto-assistant/ditto-subnet/pull/556),
  [`cda1972`](https://github.com/ditto-assistant/ditto-subnet/commit/cda19722defd8a81d2854f57e99e80c424e6cd6f))

- **platform**: Project only the KOTH detail keys the retest path reads
  ([#563](https://github.com/ditto-assistant/ditto-subnet/pull/563),
  [`b77a740`](https://github.com/ditto-assistant/ditto-subnet/commit/b77a740e02ef8f1d4178003216e199d75cd0dc55))

- **platform**: Serve legacy leaderboard families with zero-score children
  ([#557](https://github.com/ditto-assistant/ditto-subnet/pull/557),
  [`c21a1c8`](https://github.com/ditto-assistant/ditto-subnet/commit/c21a1c86fcaa389c398877d2ebb6bd9c47c8b1e5))

- **platform**: Stop hydrating score telemetry in the allocator floor read
  ([#559](https://github.com/ditto-assistant/ditto-subnet/pull/559),
  [`a64dc8b`](https://github.com/ditto-assistant/ditto-subnet/commit/a64dc8bfa182333bcaba503fb8be3d2537b008f7))


## v0.45.2 (2026-08-06)

### Bug Fixes

- **infra**: Import existing validator Pylon secrets
  ([#538](https://github.com/ditto-assistant/ditto-subnet/pull/538),
  [`220c095`](https://github.com/ditto-assistant/ditto-subnet/commit/220c0951b079bc93e361d4cb3911f7282c173fe3))

- **release**: Deploy datagen semantic releases
  ([#551](https://github.com/ditto-assistant/ditto-subnet/pull/551),
  [`6ad56f5`](https://github.com/ditto-assistant/ditto-subnet/commit/6ad56f56c5ced59efb9d408fcb941ffd72e3475b))


## v0.45.1 (2026-08-06)

### Bug Fixes

- **release**: Verify vendored relay source label
  ([#413](https://github.com/ditto-assistant/ditto-subnet/pull/413),
  [`8b04361`](https://github.com/ditto-assistant/ditto-subnet/commit/8b04361663f4731733094a90c9dbe71d12787626))

### Chores

- **ci**: Scope docker layer caches per release image
  ([#415](https://github.com/ditto-assistant/ditto-subnet/pull/415),
  [`c7c226a`](https://github.com/ditto-assistant/ditto-subnet/commit/c7c226ad448c9a4fff3360c9ec24d5a94bf77ed4))


## v0.45.0 (2026-08-06)

### Bug Fixes

- **ci**: Pass OIDC permission to reusable deploys
  ([#406](https://github.com/ditto-assistant/ditto-subnet/pull/406),
  [`27b6c02`](https://github.com/ditto-assistant/ditto-subnet/commit/27b6c02105064f1da68fdacec10c18f44d49acf3))

- **infra**: Fetch release ancestry before planning
  ([#407](https://github.com/ditto-assistant/ditto-subnet/pull/407),
  [`b568681`](https://github.com/ditto-assistant/ditto-subnet/commit/b5686810397aa0fe47ab49078431cc2190936fed))

- **release**: Harden screener capacity activation
  ([#382](https://github.com/ditto-assistant/ditto-subnet/pull/382),
  [`512067f`](https://github.com/ditto-assistant/ditto-subnet/commit/512067f1c5842f456f67ce3d42065bb648a02599))

- **release**: Require Python 3.12 for root package
  ([#412](https://github.com/ditto-assistant/ditto-subnet/pull/412),
  [`382b215`](https://github.com/ditto-assistant/ditto-subnet/commit/382b2153728229283c29bbf30cc3b2d49cd1cf8c))

- **release**: Reuse plan history for version gate
  ([#410](https://github.com/ditto-assistant/ditto-subnet/pull/410),
  [`3cc77ce`](https://github.com/ditto-assistant/ditto-subnet/commit/3cc77ceaabdb1ada2506adb0248e42df43a4f10b))

### Chores

- Refresh starter-kit anti-copy reference
  ([#405](https://github.com/ditto-assistant/ditto-subnet/pull/405),
  [`e234341`](https://github.com/ditto-assistant/ditto-subnet/commit/e234341daf56e09880b211886c72d6a9ba63c421))

- Simplify CODEOWNERS ownership assignments
  ([#409](https://github.com/ditto-assistant/ditto-subnet/pull/409),
  [`73ae003`](https://github.com/ditto-assistant/ditto-subnet/commit/73ae0036b9af4181c7cbccb5cc117620877cfa7b))

- **ci**: Migrate Platform operational workflows
  ([#352](https://github.com/ditto-assistant/ditto-subnet/pull/352),
  [`51467b4`](https://github.com/ditto-assistant/ditto-subnet/commit/51467b41d0fe5d2c049622e3862a149897e143e7))

- **deps**: Bump @tanstack/solid-query from 5.100.11 to 5.101.4 in /apps/platform/dashboard
  ([#400](https://github.com/ditto-assistant/ditto-subnet/pull/400),
  [`5cb2302`](https://github.com/ditto-assistant/ditto-subnet/commit/5cb2302e35d85291565c891d9486e32d5e97908c))

- **deps**: Bump golang from 1.23-alpine to 1.26-alpine in /services/dittobench-api
  ([#396](https://github.com/ditto-assistant/ditto-subnet/pull/396),
  [`9191ee1`](https://github.com/ditto-assistant/ditto-subnet/commit/9191ee1a13c784d5059f30fdaf64fb66dc179b63))

- **deps**: Bump huggingface/text-embeddings-inference from cpu-1.8.2 to cpu-1.9.3 in
  /apps/platform/docker/embedder ([#403](https://github.com/ditto-assistant/ditto-subnet/pull/403),
  [`411cdff`](https://github.com/ditto-assistant/ditto-subnet/commit/411cdff92f79a07bfb0f45f44dc7bdae4088b5fc))

- **deps**: Bump the actions group with 14 updates
  ([#404](https://github.com/ditto-assistant/ditto-subnet/pull/404),
  [`42d8a39`](https://github.com/ditto-assistant/ditto-subnet/commit/42d8a39a2cf546215deaf4aaf88d6fd59584b41b))

- **deps-dev**: Bump @types/node from 24.10.14 to 26.1.2 in /apps/platform/dashboard
  ([#398](https://github.com/ditto-assistant/ditto-subnet/pull/398),
  [`110bf16`](https://github.com/ditto-assistant/ditto-subnet/commit/110bf1600f9ec3e874da53aa2b6dcdb0371222c7))

- **deps-dev**: Bump typescript from 5.9.3 to 7.0.2 in /apps/platform/dashboard
  ([#402](https://github.com/ditto-assistant/ditto-subnet/pull/402),
  [`17baf7a`](https://github.com/ditto-assistant/ditto-subnet/commit/17baf7a35f602e33770392c07354cf30e375aa4e))

- **deps-dev**: Update setuptools requirement from <83,>=77 to >=77,<84 in
  /services/dittobench-api/integrations/hermes
  ([#399](https://github.com/ditto-assistant/ditto-subnet/pull/399),
  [`31cd7f4`](https://github.com/ditto-assistant/ditto-subnet/commit/31cd7f4812b06ebbd47e63fca352cd7393fe909e))

### Features

- Bring miner starter kit into monorepo
  ([#354](https://github.com/ditto-assistant/ditto-subnet/pull/354),
  [`2c9528b`](https://github.com/ditto-assistant/ditto-subnet/commit/2c9528bf6024499ab82892a1340c72f7efb5b9ab))

- Federate screener capacity across providers
  ([#349](https://github.com/ditto-assistant/ditto-subnet/pull/349),
  [`630e8a2`](https://github.com/ditto-assistant/ditto-subnet/commit/630e8a2428d3eacce1cb9166e5cd5df89dac165e))

- Gate hosted deploys and trusted builds
  ([#351](https://github.com/ditto-assistant/ditto-subnet/pull/351),
  [`5e9c319`](https://github.com/ditto-assistant/ditto-subnet/commit/5e9c31959c60ff82f7c7605919cc0450f3df514c))

- Migrate DittoBench datagen research
  ([#372](https://github.com/ditto-assistant/ditto-subnet/pull/372),
  [`b3f8080`](https://github.com/ditto-assistant/ditto-subnet/commit/b3f808089747f7cb2e93d80c88dec0cf864f3ea4))

- Migrate DittoBench into subnet monorepo
  ([#346](https://github.com/ditto-assistant/ditto-subnet/pull/346),
  [`21dbf7f`](https://github.com/ditto-assistant/ditto-subnet/commit/21dbf7f09260fbe1dd4d27114329115109417b57))

- Migrate Platform into subnet monorepo
  ([#347](https://github.com/ditto-assistant/ditto-subnet/pull/347),
  [`de8ab60`](https://github.com/ditto-assistant/ditto-subnet/commit/de8ab60f195a18d5d837c87c0e1da71c4dd7aec7))

- Migrate screener into subnet monorepo
  ([#348](https://github.com/ditto-assistant/ditto-subnet/pull/348),
  [`da8d767`](https://github.com/ditto-assistant/ditto-subnet/commit/da8d76785f67cb451ad8c771ef473b049d3eced5))

- Migrate subnet Backroom controls
  ([#350](https://github.com/ditto-assistant/ditto-subnet/pull/350),
  [`2b02d6c`](https://github.com/ditto-assistant/ditto-subnet/commit/2b02d6c1a3035d7840d8816aeb9989c6753498fe))

- **agent**: Add indexed monorepo skills
  ([#381](https://github.com/ditto-assistant/ditto-subnet/pull/381),
  [`91eb3df`](https://github.com/ditto-assistant/ditto-subnet/commit/91eb3df2e91c046d2470b946cb1866709634e248))

- **infra**: Migrate subnet runtime ownership
  ([#371](https://github.com/ditto-assistant/ditto-subnet/pull/371),
  [`08a9c93`](https://github.com/ditto-assistant/ditto-subnet/commit/08a9c93dfd6e2bdd967bb9961e516e51e4c4076f))

- **release**: Automate subnet runtime delivery
  ([#380](https://github.com/ditto-assistant/ditto-subnet/pull/380),
  [`5e00eb9`](https://github.com/ditto-assistant/ditto-subnet/commit/5e00eb95fddd74b616f27ae31a07065ef8de82be))

- **release**: Gate artifacts by affected component
  ([#345](https://github.com/ditto-assistant/ditto-subnet/pull/345),
  [`cb541e9`](https://github.com/ditto-assistant/ditto-subnet/commit/cb541e95c35d6d6e4eac0813164a2ea55a52eea7))


## v0.44.4 (2026-08-05)

### Bug Fixes

- Repin dittobench api ([#379](https://github.com/ditto-assistant/ditto-subnet/pull/379),
  [`a434630`](https://github.com/ditto-assistant/ditto-subnet/commit/a434630fe6525632ef4b7bff75df9c17cb61ade9))


## v0.44.3 (2026-08-05)

### Bug Fixes

- Preserve inference allowance failures
  ([#369](https://github.com/ditto-assistant/ditto-subnet/pull/369),
  [`3407969`](https://github.com/ditto-assistant/ditto-subnet/commit/340796919e4c460fe8b9c776ff6fb6560042ff80))


## v0.44.2 (2026-08-05)

### Bug Fixes

- Repin dittobench api ([#378](https://github.com/ditto-assistant/ditto-subnet/pull/378),
  [`a7b9685`](https://github.com/ditto-assistant/ditto-subnet/commit/a7b9685068fb88e200b1c8587aaa09661d8a33be))


## v0.44.1 (2026-08-04)

### Bug Fixes

- Restore v8 scorer negotiation on rolling upgrades
  ([#374](https://github.com/ditto-assistant/ditto-subnet/pull/374),
  [`fc694c7`](https://github.com/ditto-assistant/ditto-subnet/commit/fc694c7908817019018fa993a34f93110afc374d))


## v0.44.0 (2026-08-04)

### Chores

- **docs**: Align owner-link copy policy
  ([#307](https://github.com/ditto-assistant/ditto-subnet/pull/307),
  [`ffefa97`](https://github.com/ditto-assistant/ditto-subnet/commit/ffefa976962a64884cd39ab2501a0e9e02a70079))

- **security**: Lock CI supply chain inputs
  ([#324](https://github.com/ditto-assistant/ditto-subnet/pull/324),
  [`41b2926`](https://github.com/ditto-assistant/ditto-subnet/commit/41b29262988e564cfe64757e6422e475f6d7a548))

### Features

- **validator**: Retire pre-v8 scoring paths
  ([#370](https://github.com/ditto-assistant/ditto-subnet/pull/370),
  [`83a2c6b`](https://github.com/ditto-assistant/ditto-subnet/commit/83a2c6b61ce2b5ffd020e67a44cdc536683418f7))


## v0.43.17 (2026-08-04)

### Bug Fixes

- Repin dittobench api ([#368](https://github.com/ditto-assistant/ditto-subnet/pull/368),
  [`20b2a56`](https://github.com/ditto-assistant/ditto-subnet/commit/20b2a56a3c02de81178511e4eeccaac508b05361))


## v0.43.16 (2026-08-04)

### Bug Fixes

- **validator**: Recover orphaned bootstrap drains
  ([#366](https://github.com/ditto-assistant/ditto-subnet/pull/366),
  [`863011c`](https://github.com/ditto-assistant/ditto-subnet/commit/863011c830832f2e8c12dad5603578af6a2d822b))


## v0.43.15 (2026-08-03)

### Bug Fixes

- Ship patched Pylon weight transport
  ([#367](https://github.com/ditto-assistant/ditto-subnet/pull/367),
  [`75c5f02`](https://github.com/ditto-assistant/ditto-subnet/commit/75c5f023cfe86d17a75da29fb71452423772d5a0))


## v0.43.14 (2026-08-03)

### Bug Fixes

- Recover verified interrupted source updates
  ([#365](https://github.com/ditto-assistant/ditto-subnet/pull/365),
  [`09c2e06`](https://github.com/ditto-assistant/ditto-subnet/commit/09c2e06322f2f7a1d877aee99606292312090aad))


## v0.43.13 (2026-08-03)

### Bug Fixes

- **validator**: Keep idle slots through concurrent claim races
  ([#364](https://github.com/ditto-assistant/ditto-subnet/pull/364),
  [`3edf478`](https://github.com/ditto-assistant/ditto-subnet/commit/3edf4782f4c03fad9edc7257169024cd778be40c))


## v0.43.12 (2026-08-03)

### Bug Fixes

- Route hardcoded OpenRouter through scorer shim
  ([#362](https://github.com/ditto-assistant/ditto-subnet/pull/362),
  [`8cb5817`](https://github.com/ditto-assistant/ditto-subnet/commit/8cb58176168243bf5263727f5c7f5a62666d06c6))


## v0.43.11 (2026-08-03)

### Bug Fixes

- Repin dittobench api ([#361](https://github.com/ditto-assistant/ditto-subnet/pull/361),
  [`42b04fa`](https://github.com/ditto-assistant/ditto-subnet/commit/42b04fa598c76310dbccfd96d4eccc8fc9fe9b49))


## v0.43.10 (2026-08-03)

### Bug Fixes

- Drain source stack before scorer replacement
  ([#359](https://github.com/ditto-assistant/ditto-subnet/pull/359),
  [`81775cc`](https://github.com/ditto-assistant/ditto-subnet/commit/81775cc021b79ab3215253d46e6902b185874d1f))


## v0.43.9 (2026-08-03)

### Bug Fixes

- Honor elastic continual retest ceiling
  ([#360](https://github.com/ditto-assistant/ditto-subnet/pull/360),
  [`2ce7d7b`](https://github.com/ditto-assistant/ditto-subnet/commit/2ce7d7ba90da765bbdb06efe60050eff13e9ffff))


## v0.43.8 (2026-08-03)

### Bug Fixes

- Repin dittobench api ([#358](https://github.com/ditto-assistant/ditto-subnet/pull/358),
  [`b9e7314`](https://github.com/ditto-assistant/ditto-subnet/commit/b9e7314aa66714f1e983db83197c2ae6be5cae2f))


## v0.43.7 (2026-08-03)

### Bug Fixes

- Report relay recovery waits in validator heartbeats
  ([#357](https://github.com/ditto-assistant/ditto-subnet/pull/357),
  [`cee7aac`](https://github.com/ditto-assistant/ditto-subnet/commit/cee7aac1a0c856cccf95a5e1f6e729e39feca9e8))


## v0.43.6 (2026-08-02)

### Bug Fixes

- Repin dittobench api ([#356](https://github.com/ditto-assistant/ditto-subnet/pull/356),
  [`cb28f10`](https://github.com/ditto-assistant/ditto-subnet/commit/cb28f104c6b5094a9d3591d8651e0cdb74e0a27a))


## v0.43.5 (2026-08-02)

### Bug Fixes

- Route inference over the direct platform origin
  ([#355](https://github.com/ditto-assistant/ditto-subnet/pull/355),
  [`468e513`](https://github.com/ditto-assistant/ditto-subnet/commit/468e5131b80238ed4a1c608af484eeb77a4acf1c))


## v0.43.4 (2026-08-02)

### Bug Fixes

- Repin dittobench api ([#344](https://github.com/ditto-assistant/ditto-subnet/pull/344),
  [`b8611b7`](https://github.com/ditto-assistant/ditto-subnet/commit/b8611b74b93bbe81226482bdf8ba6c48fcf1486b))


## v0.43.3 (2026-08-02)

### Bug Fixes

- Retry transient inference exchange failures
  ([#343](https://github.com/ditto-assistant/ditto-subnet/pull/343),
  [`5f6f012`](https://github.com/ditto-assistant/ditto-subnet/commit/5f6f012be7c457872e131e20141d2d206216dd46))


## v0.43.2 (2026-08-02)

### Bug Fixes

- Let miners replace rejected payments
  ([#342](https://github.com/ditto-assistant/ditto-subnet/pull/342),
  [`9e01fcc`](https://github.com/ditto-assistant/ditto-subnet/commit/9e01fccc45a917558542f5b684e54ae977916829))


## v0.43.1 (2026-08-01)

### Bug Fixes

- Clarify TAO fee and paid retry windows
  ([#340](https://github.com/ditto-assistant/ditto-subnet/pull/340),
  [`dc8dc34`](https://github.com/ditto-assistant/ditto-subnet/commit/dc8dc34aa88c0f53e1f920d5f9ad87fa99978888))


## v0.43.0 (2026-08-01)

### Chores

- **tests**: Allow repeated monotonic progress heartbeats
  ([#338](https://github.com/ditto-assistant/ditto-subnet/pull/338),
  [`333f83b`](https://github.com/ditto-assistant/ditto-subnet/commit/333f83bb362d07681ec6fca6a28d84de6eca47f2))

### Features

- Fold relative efficiency after continual scores
  ([#318](https://github.com/ditto-assistant/ditto-subnet/pull/318),
  [`e71b25b`](https://github.com/ditto-assistant/ditto-subnet/commit/e71b25b5058c55cb146cafcd0b5690d41a5defb7))


## v0.42.18 (2026-08-01)

### Bug Fixes

- Repin dittobench api ([#337](https://github.com/ditto-assistant/ditto-subnet/pull/337),
  [`04c3dd3`](https://github.com/ditto-assistant/ditto-subnet/commit/04c3dd3d438ddedca292844848912d3a631a531a))


## v0.42.17 (2026-08-01)

### Bug Fixes

- **validator**: Retain delayed progress heartbeats
  ([#336](https://github.com/ditto-assistant/ditto-subnet/pull/336),
  [`e8446ae`](https://github.com/ditto-assistant/ditto-subnet/commit/e8446ae6417e362e30dbaee33bd9df699fd592cd))


## v0.42.16 (2026-07-31)

### Bug Fixes

- Repin dittobench api ([#335](https://github.com/ditto-assistant/ditto-subnet/pull/335),
  [`bf4d940`](https://github.com/ditto-assistant/ditto-subnet/commit/bf4d9402e356f0f4fad3c30f5bb6b31734a05f5d))


## v0.42.15 (2026-07-31)

### Bug Fixes

- Retain portable screened image identity
  ([#331](https://github.com/ditto-assistant/ditto-subnet/pull/331),
  [`21affa3`](https://github.com/ditto-assistant/ditto-subnet/commit/21affa38f79d7089c9713e0bed1f5f16e4b100e1))

- **validator**: Restore v0.41 sandbox compatibility
  ([#332](https://github.com/ditto-assistant/ditto-subnet/pull/332),
  [`3c876d6`](https://github.com/ditto-assistant/ditto-subnet/commit/3c876d655e95aec67d06f54aebe0e4d253082132))


## v0.42.14 (2026-07-31)

### Bug Fixes

- Poll validator updates every five minutes
  ([#330](https://github.com/ditto-assistant/ditto-subnet/pull/330),
  [`3209b00`](https://github.com/ditto-assistant/ditto-subnet/commit/3209b000776f791c78f875c40bf9778a58976b24))


## v0.42.13 (2026-07-31)

### Bug Fixes

- Defer unreadable AppArmor state to Docker
  ([#329](https://github.com/ditto-assistant/ditto-subnet/pull/329),
  [`762a9a9`](https://github.com/ditto-assistant/ditto-subnet/commit/762a9a9f31add31f6f518cf250ba0adea2bd9141))


## v0.42.12 (2026-07-31)

### Bug Fixes

- Allow non-root AppArmor preflight
  ([#328](https://github.com/ditto-assistant/ditto-subnet/pull/328),
  [`1ec4fbd`](https://github.com/ditto-assistant/ditto-subnet/commit/1ec4fbd30d689049a0fb7eb90bb141c5e6f80e95))


## v0.42.11 (2026-07-31)

### Bug Fixes

- Repin dittobench api ([#327](https://github.com/ditto-assistant/ditto-subnet/pull/327),
  [`5aded57`](https://github.com/ditto-assistant/ditto-subnet/commit/5aded57cd864946ca9e358b3563ad4e32422e90f))


## v0.42.10 (2026-07-31)

### Bug Fixes

- Reacquire pruned stack descriptors
  ([#326](https://github.com/ditto-assistant/ditto-subnet/pull/326),
  [`8254066`](https://github.com/ditto-assistant/ditto-subnet/commit/8254066c44028d402c0f23499788838494e4fe73))


## v0.42.9 (2026-07-31)

### Bug Fixes

- Support restricted AppArmor user namespaces
  ([#325](https://github.com/ditto-assistant/ditto-subnet/pull/325),
  [`c2946cb`](https://github.com/ditto-assistant/ditto-subnet/commit/c2946cb9415fdd82f60259e772f42e649bb3fab4))


## v0.42.8 (2026-07-31)

### Bug Fixes

- **release**: Preserve sandbox security defaults
  ([#323](https://github.com/ditto-assistant/ditto-subnet/pull/323),
  [`7e630c1`](https://github.com/ditto-assistant/ditto-subnet/commit/7e630c1964c9123cd44334e2a91fcc7884d7d0bb))


## v0.42.7 (2026-07-31)

### Bug Fixes

- **release**: Validate runtime dependencies
  ([#321](https://github.com/ditto-assistant/ditto-subnet/pull/321),
  [`f785da3`](https://github.com/ditto-assistant/ditto-subnet/commit/f785da3d76d96f13b5cf70cc3273aaa041f5b2f6))


## v0.42.6 (2026-07-31)

### Bug Fixes

- Retry transient stack dependency readiness
  ([#319](https://github.com/ditto-assistant/ditto-subnet/pull/319),
  [`84801a5`](https://github.com/ditto-assistant/ditto-subnet/commit/84801a504097406164f0dd672e763eca2823d252))


## v0.42.5 (2026-07-31)

### Bug Fixes

- Gate validator releases with updater e2e
  ([#317](https://github.com/ditto-assistant/ditto-subnet/pull/317),
  [`10f47ab`](https://github.com/ditto-assistant/ditto-subnet/commit/10f47ab9b87ec4b2943403c647096142440980e2))


## v0.42.4 (2026-07-31)

### Bug Fixes

- Support four-core validator hosts
  ([#316](https://github.com/ditto-assistant/ditto-subnet/pull/316),
  [`1b2925d`](https://github.com/ditto-assistant/ditto-subnet/commit/1b2925d5861f4ecffbb1f9f45fb827d1a1b22240))


## v0.42.3 (2026-07-31)

### Bug Fixes

- **release**: Restore frozen updater compatibility
  ([#315](https://github.com/ditto-assistant/ditto-subnet/pull/315),
  [`adeb108`](https://github.com/ditto-assistant/ditto-subnet/commit/adeb108ebcdcc8334d0728e011c4323edf0a6073))


## v0.42.2 (2026-07-31)

### Bug Fixes

- Repin dittobench api ([#314](https://github.com/ditto-assistant/ditto-subnet/pull/314),
  [`5d0553d`](https://github.com/ditto-assistant/ditto-subnet/commit/5d0553d7f4ded1c8c0a41a73323e85db58bf890b))

### Chores

- **v8**: Repin ordered world evidence
  ([#313](https://github.com/ditto-assistant/ditto-subnet/pull/313),
  [`b5a953a`](https://github.com/ditto-assistant/ditto-subnet/commit/b5a953a1e734200aba31ec1207731a246c0ff23d))


## v0.42.1 (2026-07-31)

### Bug Fixes

- **release**: Preserve the retired relay bridge
  ([#312](https://github.com/ditto-assistant/ditto-subnet/pull/312),
  [`f7a9b86`](https://github.com/ditto-assistant/ditto-subnet/commit/f7a9b8678bf99aa880273692a3a68834228656d4))


## v0.42.0 (2026-07-31)

### Features

- **validator**: Isolate v8 harness execution
  ([#304](https://github.com/ditto-assistant/ditto-subnet/pull/304),
  [`6dc3911`](https://github.com/ditto-assistant/ditto-subnet/commit/6dc3911393fa71f018e37a3149628e765f4d8090))


## v0.41.0 (2026-07-31)

### Features

- **docs**: Make harness submissions language-neutral
  ([#303](https://github.com/ditto-assistant/ditto-subnet/pull/303),
  [`b148951`](https://github.com/ditto-assistant/ditto-subnet/commit/b148951f9fe2a4f66293fcab0586c16f25c6adff))


## v0.40.5 (2026-07-31)

### Bug Fixes

- Dispatch retests from idle validator slots
  ([#311](https://github.com/ditto-assistant/ditto-subnet/pull/311),
  [`1d69300`](https://github.com/ditto-assistant/ditto-subnet/commit/1d693003ab4776aa8efb5d4c13ed37a05da25153))

- Probe live sandbox namespace health
  ([#309](https://github.com/ditto-assistant/ditto-subnet/pull/309),
  [`60c28b1`](https://github.com/ditto-assistant/ditto-subnet/commit/60c28b173c3f38a0a4ad0f9127904864c9e480c3))


## v0.40.4 (2026-07-30)

### Bug Fixes

- Keep continual retests using idle slots
  ([#310](https://github.com/ditto-assistant/ditto-subnet/pull/310),
  [`f9bfcfc`](https://github.com/ditto-assistant/ditto-subnet/commit/f9bfcfcb8d49c2253e1e341f466b7a22a879a863))


## v0.40.3 (2026-07-30)

### Bug Fixes

- **release**: Bridge frozen managed updaters
  ([#308](https://github.com/ditto-assistant/ditto-subnet/pull/308),
  [`7defe30`](https://github.com/ditto-assistant/ditto-subnet/commit/7defe30b8f098df5a30f4565c82501298d567a4f))


## v0.40.2 (2026-07-30)

### Bug Fixes

- **validator**: Fill idle slots with retest catchup
  ([#306](https://github.com/ditto-assistant/ditto-subnet/pull/306),
  [`a358e52`](https://github.com/ditto-assistant/ditto-subnet/commit/a358e52ec5ed52821d52a4a51d54c82dd2053dc9))

### Chores

- **docs**: Add owner-link signing runbook
  ([#301](https://github.com/ditto-assistant/ditto-subnet/pull/301),
  [`4d7f975`](https://github.com/ditto-assistant/ditto-subnet/commit/4d7f975070e2b9e4c6858dbc511cd12389cf960e))

- **weights**: Lock retained-sample fold semantics
  ([#302](https://github.com/ditto-assistant/ditto-subnet/pull/302),
  [`feddc78`](https://github.com/ditto-assistant/ditto-subnet/commit/feddc7824bad4ad101ff1b0771b64e954eb98858))


## v0.40.1 (2026-07-30)

### Bug Fixes

- Reuse payment for replacement uploads
  ([#300](https://github.com/ditto-assistant/ditto-subnet/pull/300),
  [`173500b`](https://github.com/ditto-assistant/ditto-subnet/commit/173500be7fe3d1ee4c018cf8cc68353e90f3490b))


## v0.40.0 (2026-07-29)

### Chores

- **miner**: Name the model v7 actually locks harnesses to
  ([#276](https://github.com/ditto-assistant/ditto-subnet/pull/276),
  [`d930817`](https://github.com/ditto-assistant/ditto-subnet/commit/d930817b6d6e0f43a57005fc58b68ef1d281a8d8))

### Features

- **miner-cli**: Offer owner link on wallet rotation
  ([#298](https://github.com/ditto-assistant/ditto-subnet/pull/298),
  [`e0bc188`](https://github.com/ditto-assistant/ditto-subnet/commit/e0bc1888a7f6e6bd2af58af1adbba3c8aa1d2296))

- **validator**: Decline to claim tickets when the host is out of headroom
  ([#283](https://github.com/ditto-assistant/ditto-subnet/pull/283),
  [`fd3cac1`](https://github.com/ditto-assistant/ditto-subnet/commit/fd3cac1ab0dd568c5f455cb69fe7c3f0f066c2bc))


## v0.39.1 (2026-07-29)

### Bug Fixes

- **miner**: Stop reporting a banked payment credit as a new submission
  ([#275](https://github.com/ditto-assistant/ditto-subnet/pull/275),
  [`63e5334`](https://github.com/ditto-assistant/ditto-subnet/commit/63e5334878cbc60c60ebe0fb75895a2d5f7e2c81))


## v0.39.0 (2026-07-29)

### Chores

- **miner**: Drop the preflight handler requirement
  ([#293](https://github.com/ditto-assistant/ditto-subnet/pull/293),
  [`5bf5f6c`](https://github.com/ditto-assistant/ditto-subnet/commit/5bf5f6c60b272b93282e7be8627c30e278fe31b7))

### Features

- Retire validator-local inference sidecars
  ([#295](https://github.com/ditto-assistant/ditto-subnet/pull/295),
  [`6ecfbe2`](https://github.com/ditto-assistant/ditto-subnet/commit/6ecfbe2d94c3bb1ee9143ad04c101b20164fe87e))

- **validator**: Negotiate gated benchmark v8
  ([#294](https://github.com/ditto-assistant/ditto-subnet/pull/294),
  [`6182108`](https://github.com/ditto-assistant/ditto-subnet/commit/618210842c7913bd3e49ccb973db4b0f031db254))


## v0.38.0 (2026-07-29)

### Features

- **miner-cli**: Add `ditto attest` for symmetric owner links
  ([#278](https://github.com/ditto-assistant/ditto-subnet/pull/278),
  [`9c88790`](https://github.com/ditto-assistant/ditto-subnet/commit/9c8879004e49c5d15189140bd912b53484ec8b5e))


## v0.37.6 (2026-07-29)

### Bug Fixes

- Repin dittobench api ([#297](https://github.com/ditto-assistant/ditto-subnet/pull/297),
  [`695599e`](https://github.com/ditto-assistant/ditto-subnet/commit/695599eb76d5f7e56d392f4ba58ea7eadac2e7f1))


## v0.37.5 (2026-07-28)

### Bug Fixes

- Repin dittobench api ([#292](https://github.com/ditto-assistant/ditto-subnet/pull/292),
  [`a89da6f`](https://github.com/ditto-assistant/ditto-subnet/commit/a89da6fe951b58657c27f212632b09a5cacf4087))


## v0.37.4 (2026-07-28)

### Bug Fixes

- **validator**: Widen failure_detail from 200 to 4096 chars
  ([#291](https://github.com/ditto-assistant/ditto-subnet/pull/291),
  [`1b4f031`](https://github.com/ditto-assistant/ditto-subnet/commit/1b4f031f3371bcd858971c064fe02e73a8039260))


## v0.37.3 (2026-07-28)

### Bug Fixes

- **validator**: Keep agent-attributable inference declines out of no-fault
  ([#288](https://github.com/ditto-assistant/ditto-subnet/pull/288),
  [`77613de`](https://github.com/ditto-assistant/ditto-subnet/commit/77613de223e76f3191f06770809626fdf1e5782b))

- **validator**: Stop charging screened-image acquisition to the miner
  ([#286](https://github.com/ditto-assistant/ditto-subnet/pull/286),
  [`b7a0e0c`](https://github.com/ditto-assistant/ditto-subnet/commit/b7a0e0c207925ea32f6bbceda047bfb2cba29322))


## v0.37.2 (2026-07-28)

### Bug Fixes

- Repin dittobench api ([#289](https://github.com/ditto-assistant/ditto-subnet/pull/289),
  [`da4bc6a`](https://github.com/ditto-assistant/ditto-subnet/commit/da4bc6a064ef20092988e56830a598c34579ef5d))


## v0.37.1 (2026-07-28)

### Bug Fixes

- **validator**: Stop retiring idle slots for the rest of the sweep
  ([#287](https://github.com/ditto-assistant/ditto-subnet/pull/287),
  [`d848a27`](https://github.com/ditto-assistant/ditto-subnet/commit/d848a271b381921d241e55ff2a6abe03cc5bbfc9))


## v0.37.0 (2026-07-28)

### Bug Fixes

- Repin dittobench api ([#285](https://github.com/ditto-assistant/ditto-subnet/pull/285),
  [`e908e86`](https://github.com/ditto-assistant/ditto-subnet/commit/e908e862f47ce71a8941825b17441fc2aeccbf6a))

### Features

- **validator**: Cancel a run whose lease the platform revoked (heartbeat v17)
  ([#284](https://github.com/ditto-assistant/ditto-subnet/pull/284),
  [`de6b893`](https://github.com/ditto-assistant/ditto-subnet/commit/de6b8934a7a96426a8210224d4345ad49a712cfe))


## v0.36.0 (2026-07-27)

### Features

- **validator**: Advertise the protocol maximum eight slots
  ([#280](https://github.com/ditto-assistant/ditto-subnet/pull/280),
  [`08959ec`](https://github.com/ditto-assistant/ditto-subnet/commit/08959ecd14bd82af41f03425c5c475502a4978c7))


## v0.35.2 (2026-07-27)

### Bug Fixes

- **validator**: Report which failure killed the run, not just its class
  ([#282](https://github.com/ditto-assistant/ditto-subnet/pull/282),
  [`7f81e0f`](https://github.com/ditto-assistant/ditto-subnet/commit/7f81e0f177ca704ba63cfb2ed135a0c24a36376d))


## v0.35.1 (2026-07-27)

### Bug Fixes

- **validator**: Resolve every ticket before its lease expires
  ([#279](https://github.com/ditto-assistant/ditto-subnet/pull/279),
  [`f9e9ccf`](https://github.com/ditto-assistant/ditto-subnet/commit/f9e9ccfb918791f45ff54d072770892406a83dcd))


## v0.35.0 (2026-07-27)

### Chores

- **miner**: Publish the score-to-incentive propagation SLA
  ([#272](https://github.com/ditto-assistant/ditto-subnet/pull/272),
  [`50a69ec`](https://github.com/ditto-assistant/ditto-subnet/commit/50a69ecdde04a9a91e03be04800156ef3a240d6a))

### Features

- **validator**: Report a leased slot from the moment it is claimed (v16)
  ([#274](https://github.com/ditto-assistant/ditto-subnet/pull/274),
  [`445e8a1`](https://github.com/ditto-assistant/ditto-subnet/commit/445e8a19ba77cb3820fa5f7947374362b3d7aadf))


## v0.34.1 (2026-07-26)

### Bug Fixes

- **validator**: Resume weights on the epoch remainder after a drain
  ([#273](https://github.com/ditto-assistant/ditto-subnet/pull/273),
  [`f209378`](https://github.com/ditto-assistant/ditto-subnet/commit/f20937889a06b91c5dfdc0673117d7ec126f8ca3))


## v0.34.0 (2026-07-26)

### Features

- **validator**: Plan the retest round the operator asked for
  ([#269](https://github.com/ditto-assistant/ditto-subnet/pull/269),
  [`db9daff`](https://github.com/ditto-assistant/ditto-subnet/commit/db9daff5678da40e837718cfb4582d340f8da26c))


## v0.33.3 (2026-07-26)

### Bug Fixes

- **validator**: Report retest progress on the slot the platform leased
  ([#270](https://github.com/ditto-assistant/ditto-subnet/pull/270),
  [`76a8fea`](https://github.com/ditto-assistant/ditto-subnet/commit/76a8fea3b18d6aaa02418c24ab1f2ec46e1a1b0d))


## v0.33.2 (2026-07-26)

### Bug Fixes

- Repin dittobench api ([#268](https://github.com/ditto-assistant/ditto-subnet/pull/268),
  [`340aef2`](https://github.com/ditto-assistant/ditto-subnet/commit/340aef2a5bf89d43e283f5a4970fdb42a3c39fde))


## v0.33.1 (2026-07-26)

### Bug Fixes

- Repin dittobench api ([#267](https://github.com/ditto-assistant/ditto-subnet/pull/267),
  [`a70c6b8`](https://github.com/ditto-assistant/ditto-subnet/commit/a70c6b8d9cbf15eb60e1e7158f80f069b4b3e68f))


## v0.33.0 (2026-07-25)

### Chores

- Sync LedgerEntry wire copy with the platform contract
  ([#266](https://github.com/ditto-assistant/ditto-subnet/pull/266),
  [`a00603f`](https://github.com/ditto-assistant/ditto-subnet/commit/a00603f2dedad28cd35dd88f59b6e956967aa7db))

### Features

- Retire the legacy validator-only auto-updater
  ([#172](https://github.com/ditto-assistant/ditto-subnet/pull/172),
  [`ab6542b`](https://github.com/ditto-assistant/ditto-subnet/commit/ab6542bb92401ce1cc6540c4dfaf3525a658792c))


## v0.32.3 (2026-07-25)

### Bug Fixes

- Repin dittobench api ([#263](https://github.com/ditto-assistant/ditto-subnet/pull/263),
  [`2e79d4d`](https://github.com/ditto-assistant/ditto-subnet/commit/2e79d4d40aab0a7302d0fc6c2f11e217d3082312))


## v0.32.2 (2026-07-25)

### Bug Fixes

- **validator**: Claim a benchmark slot before the inference hand-off
  ([#265](https://github.com/ditto-assistant/ditto-subnet/pull/265),
  [`31e5d2c`](https://github.com/ditto-assistant/ditto-subnet/commit/31e5d2cab5ee55f41ee07af18be0097bb4852a30))


## v0.32.1 (2026-07-25)

### Bug Fixes

- **validator**: Stop a dead local Ollama from blocking benchmark v7
  ([#264](https://github.com/ditto-assistant/ditto-subnet/pull/264),
  [`9c9e3f1`](https://github.com/ditto-assistant/ditto-subnet/commit/9c9e3f1f87327ed7bbe165d7906ad94189e678a7))


## v0.32.0 (2026-07-25)

### Features

- **validator**: Ship real bench-slot concurrency and stop failing closed on it
  ([#258](https://github.com/ditto-assistant/ditto-subnet/pull/258),
  [`64ed758`](https://github.com/ditto-assistant/ditto-subnet/commit/64ed758923c45f09a34238168bd85b388d5457a6))


## v0.31.0 (2026-07-25)

### Bug Fixes

- Repin dittobench api ([#262](https://github.com/ditto-assistant/ditto-subnet/pull/262),
  [`8cf05f1`](https://github.com/ditto-assistant/ditto-subnet/commit/8cf05f178e8956d3dc6097030e69e29feef43250))

### Features

- **validator**: Expose hosted v7 parallelism per host, keep the Ollama lane pinned
  ([#261](https://github.com/ditto-assistant/ditto-subnet/pull/261),
  [`2864af0`](https://github.com/ditto-assistant/ditto-subnet/commit/2864af0041f3193f940e971827ef1edf31ad59a2))


## v0.30.5 (2026-07-25)

### Bug Fixes

- **validator**: Publish the generating_dataset progress stage
  ([#260](https://github.com/ditto-assistant/ditto-subnet/pull/260),
  [`b7d8555`](https://github.com/ditto-assistant/ditto-subnet/commit/b7d85557759cdece5439c83b1f993425007d43b2))


## v0.30.4 (2026-07-25)

### Bug Fixes

- Repin dittobench api ([#259](https://github.com/ditto-assistant/ditto-subnet/pull/259),
  [`426274e`](https://github.com/ditto-assistant/ditto-subnet/commit/426274e6edd2a40905156e6ebc98a925a4a7231d))


## v0.30.3 (2026-07-25)

### Bug Fixes

- **validator**: Default the inference base URL to the host production mints
  ([#257](https://github.com/ditto-assistant/ditto-subnet/pull/257),
  [`78da2ff`](https://github.com/ditto-assistant/ditto-subnet/commit/78da2ffe95fa84b5f13d4158388fefdcd367690b))


## v0.30.2 (2026-07-25)

### Bug Fixes

- Repin dittobench api ([#256](https://github.com/ditto-assistant/ditto-subnet/pull/256),
  [`bd3ca0b`](https://github.com/ditto-assistant/ditto-subnet/commit/bd3ca0bf6af4c78433653bd258e684c1f1daeb77))

- **miner**: Make paid uploads resilient
  ([#249](https://github.com/ditto-assistant/ditto-subnet/pull/249),
  [`e3bb24c`](https://github.com/ditto-assistant/ditto-subnet/commit/e3bb24c12381d1d2c714cf0e10f93b11d802bab3))


## v0.30.1 (2026-07-25)

### Bug Fixes

- **validator**: Allow the platform's inference host to differ from its API host
  ([#255](https://github.com/ditto-assistant/ditto-subnet/pull/255),
  [`a5e8be8`](https://github.com/ditto-assistant/ditto-subnet/commit/a5e8be8ff3cdebbffd7b8430244b9a47c94da1fc))


## v0.30.0 (2026-07-25)

### Features

- Report whether the scorer is serving, not just what it concluded
  ([#251](https://github.com/ditto-assistant/ditto-subnet/pull/251),
  [`24abdaf`](https://github.com/ditto-assistant/ditto-subnet/commit/24abdafda56b0115bf23ce96e8c273c86c7d616b))


## v0.29.8 (2026-07-25)

### Bug Fixes

- **sandbox**: Reject denied egress instead of dropping it
  ([#253](https://github.com/ditto-assistant/ditto-subnet/pull/253),
  [`46d6770`](https://github.com/ditto-assistant/ditto-subnet/commit/46d67703c89be054576f05def8865d7110e50a0e))


## v0.29.7 (2026-07-25)

### Bug Fixes

- Set the scorer's platform inference proxy URL (and move it to dittobench.ai)
  ([#252](https://github.com/ditto-assistant/ditto-subnet/pull/252),
  [`5a5123c`](https://github.com/ditto-assistant/ditto-subnet/commit/5a5123cf41d520b59b5f41f383180260f1863c48))


## v0.29.6 (2026-07-25)

### Bug Fixes

- Authorize the validator on the scorer inference control plane
  ([#250](https://github.com/ditto-assistant/ditto-subnet/pull/250),
  [`c7f64d7`](https://github.com/ditto-assistant/ditto-subnet/commit/c7f64d7f1f84a24f532e875ad2416da55e4e6d47))


## v0.29.5 (2026-07-25)

### Bug Fixes

- Stop descriptive scorer metadata from disabling bench v7
  ([#248](https://github.com/ditto-assistant/ditto-subnet/pull/248),
  [`7f8fa49`](https://github.com/ditto-assistant/ditto-subnet/commit/7f8fa49901da26c7d0236525eef679956910d189))


## v0.29.4 (2026-07-25)

### Bug Fixes

- Stop a stale scorer image from persisting or misreporting itself
  ([#247](https://github.com/ditto-assistant/ditto-subnet/pull/247),
  [`59adabc`](https://github.com/ditto-assistant/ditto-subnet/commit/59adabc37b19f31e56a01e28e7b733fe71175dfe))


## v0.29.3 (2026-07-24)

### Bug Fixes

- Repin dittobench api ([#224](https://github.com/ditto-assistant/ditto-subnet/pull/224),
  [`ed2cccf`](https://github.com/ditto-assistant/ditto-subnet/commit/ed2cccfef70e6aa1fac824c45c40395985b901b3))


## v0.29.2 (2026-07-24)

### Bug Fixes

- Require admission before upload payment
  ([#245](https://github.com/ditto-assistant/ditto-subnet/pull/245),
  [`9006bcd`](https://github.com/ditto-assistant/ditto-subnet/commit/9006bcd19c50e63fb9c00def030bb4b4d8ab762f))


## v0.29.1 (2026-07-24)

### Bug Fixes

- Retry hosted embedding outages ([#239](https://github.com/ditto-assistant/ditto-subnet/pull/239),
  [`f47e3c4`](https://github.com/ditto-assistant/ditto-subnet/commit/f47e3c4663bb1700b59930108d5c81112e4f731f))


## v0.29.0 (2026-07-24)

### Features

- Fold completed retest waves into miner scores
  ([#244](https://github.com/ditto-assistant/ditto-subnet/pull/244),
  [`34e4a1e`](https://github.com/ditto-assistant/ditto-subnet/commit/34e4a1ee7cd855efdda34f33127cc912b2fc4d83))


## v0.28.0 (2026-07-24)

### Chores

- **skills**: Add GitHub Stacks workflow
  ([#241](https://github.com/ditto-assistant/ditto-subnet/pull/241),
  [`1eff7af`](https://github.com/ditto-assistant/ditto-subnet/commit/1eff7af6757f45118946968a7385687799aeb3ae))

### Features

- **miner**: Handle coldkey submission cooldown
  ([#242](https://github.com/ditto-assistant/ditto-subnet/pull/242),
  [`2b1ff67`](https://github.com/ditto-assistant/ditto-subnet/commit/2b1ff67916f7a37deceb9979d9224163016f0459))


## v0.27.0 (2026-07-24)

### Features

- Support single-seed top-five retest waves
  ([#240](https://github.com/ditto-assistant/ditto-subnet/pull/240),
  [`1a5e30c`](https://github.com/ditto-assistant/ditto-subnet/commit/1a5e30cdde42cafef5b574c908cc7b9869ded1db))


## v0.26.0 (2026-07-23)

### Features

- Verify signed kings and react to changes
  ([#188](https://github.com/ditto-assistant/ditto-subnet/pull/188),
  [`de1f8f0`](https://github.com/ditto-assistant/ditto-subnet/commit/de1f8f0b907115b9b0c40e861ea4f4bf98017bbe))


## v0.25.3 (2026-07-23)

### Bug Fixes

- Poll for benchmark jobs every 30 seconds
  ([#227](https://github.com/ditto-assistant/ditto-subnet/pull/227),
  [`01d467b`](https://github.com/ditto-assistant/ditto-subnet/commit/01d467b65de73fcbea2c9bad43cac1e86224a28f))


## v0.25.2 (2026-07-23)

### Bug Fixes

- Advance validator slots after sandbox OOM
  ([#223](https://github.com/ditto-assistant/ditto-subnet/pull/223),
  [`f94e76e`](https://github.com/ditto-assistant/ditto-subnet/commit/f94e76e7404cfdc8e6de2817952afd87ba948112))


## v0.25.1 (2026-07-23)

### Bug Fixes

- Consume pinned continual retest datasets
  ([#226](https://github.com/ditto-assistant/ditto-subnet/pull/226),
  [`89aaeb6`](https://github.com/ditto-assistant/ditto-subnet/commit/89aaeb657439adba443113270e9cc1bffe7d9f91))


## v0.25.0 (2026-07-23)

### Features

- Decay high-score dethrone bands from bench v6
  ([#225](https://github.com/ditto-assistant/ditto-subnet/pull/225),
  [`995a73e`](https://github.com/ditto-assistant/ditto-subnet/commit/995a73e0b3a7c5886ff37b351a11e53bb7416ffa))


## v0.24.1 (2026-07-23)

### Bug Fixes

- Repin dittobench api ([#217](https://github.com/ditto-assistant/ditto-subnet/pull/217),
  [`25e1922`](https://github.com/ditto-assistant/ditto-subnet/commit/25e1922e2b398d667068d3f9cb85930a47ee9c7f))


## v0.24.0 (2026-07-23)

### Features

- Rebalance KOTH rewards and dethrone hysteresis
  ([#216](https://github.com/ditto-assistant/ditto-subnet/pull/216),
  [`491c9b2`](https://github.com/ditto-assistant/ditto-subnet/commit/491c9b2d45384e31792b57bc45959ba4d61d1d19))


## v0.23.1 (2026-07-23)

### Bug Fixes

- Preserve v6 ticket compatibility
  ([#222](https://github.com/ditto-assistant/ditto-subnet/pull/222),
  [`389e4f5`](https://github.com/ditto-assistant/ditto-subnet/commit/389e4f59ca5a83ef8b926ba92c118d5798cd6031))


## v0.23.0 (2026-07-23)

### Features

- Run benchmark v7 on ticket-bound routes
  ([#214](https://github.com/ditto-assistant/ditto-subnet/pull/214),
  [`88fed20`](https://github.com/ditto-assistant/ditto-subnet/commit/88fed20e062795d3f1998c4b6f0fbdb723cec379))

- Verify validator-scoped dataset seeds
  ([#220](https://github.com/ditto-assistant/ditto-subnet/pull/220),
  [`b63ee22`](https://github.com/ditto-assistant/ditto-subnet/commit/b63ee22670dda0d08193ca50971c6af665b8816c))


## v0.22.1 (2026-07-23)

### Bug Fixes

- Negotiate scorer benchmark version overlap
  ([#219](https://github.com/ditto-assistant/ditto-subnet/pull/219),
  [`0a1ca37`](https://github.com/ditto-assistant/ditto-subnet/commit/0a1ca3747745d60b4cbd4e6c71892158fd0a1f53))


## v0.22.0 (2026-07-22)

### Chores

- **docs**: Link the public platform repository
  ([#215](https://github.com/ditto-assistant/ditto-subnet/pull/215),
  [`a7fd5f0`](https://github.com/ditto-assistant/ditto-subnet/commit/a7fd5f0e5670166d16637831fdd1af1903b8c1a3))

### Features

- Continually re-benchmark the KOTH top five
  ([#202](https://github.com/ditto-assistant/ditto-subnet/pull/202),
  [`c2619a2`](https://github.com/ditto-assistant/ditto-subnet/commit/c2619a28c58520f278aebbe2349db04cc6836f8a))

- Run bounded parallel validator slots
  ([#211](https://github.com/ditto-assistant/ditto-subnet/pull/211),
  [`ca2cc99`](https://github.com/ditto-assistant/ditto-subnet/commit/ca2cc9938d9f12135ee04a80c2dfe55437e27b8e))


## v0.21.6 (2026-07-21)

### Bug Fixes

- Repin dittobench api ([#213](https://github.com/ditto-assistant/ditto-subnet/pull/213),
  [`f5c0309`](https://github.com/ditto-assistant/ditto-subnet/commit/f5c030999e307ec5278c9a69e9662cdb938e45de))


## v0.21.5 (2026-07-21)

### Bug Fixes

- Accept DittoBench v6 capability ([#212](https://github.com/ditto-assistant/ditto-subnet/pull/212),
  [`f1ffd1b`](https://github.com/ditto-assistant/ditto-subnet/commit/f1ffd1b4da8f25e8c45c7588448450430d544a97))

### Chores

- Remove Python 3.11 tests ([#210](https://github.com/ditto-assistant/ditto-subnet/pull/210),
  [`239b74e`](https://github.com/ditto-assistant/ditto-subnet/commit/239b74ec4fa85d1d721480d7c733f1bd5ed82c7a))


## v0.21.4 (2026-07-21)

### Bug Fixes

- Repin dittobench api ([#209](https://github.com/ditto-assistant/ditto-subnet/pull/209),
  [`2e30f40`](https://github.com/ditto-assistant/ditto-subnet/commit/2e30f407f753b7d81720c927dd20dd7e67c00838))


## v0.21.3 (2026-07-21)

### Bug Fixes

- Repin dittobench api ([#207](https://github.com/ditto-assistant/ditto-subnet/pull/207),
  [`2385b05`](https://github.com/ditto-assistant/ditto-subnet/commit/2385b05cced7947ec731badc581f7f76bedc5dd5))


## v0.21.2 (2026-07-21)

### Bug Fixes

- Repin dittobench api ([#206](https://github.com/ditto-assistant/ditto-subnet/pull/206),
  [`9c6eafa`](https://github.com/ditto-assistant/ditto-subnet/commit/9c6eafa21a00b71aa3c52f6f1cc0e3a24a78f775))


## v0.21.1 (2026-07-21)

### Bug Fixes

- Repin dittobench api ([#204](https://github.com/ditto-assistant/ditto-subnet/pull/204),
  [`9677d09`](https://github.com/ditto-assistant/ditto-subnet/commit/9677d09f7b37ab9c8ec4b8f26e66f7e9e318314b))

- **validator**: Relay preflight so a broken stack self-excludes instead of wedging agents
  ([#205](https://github.com/ditto-assistant/ditto-subnet/pull/205),
  [`f9f3e77`](https://github.com/ditto-assistant/ditto-subnet/commit/f9f3e77369d9b3320472f84aab22cdeba1c614aa))


## v0.21.0 (2026-07-21)

### Features

- Support benchmark v5 waste-penalty reports
  ([#194](https://github.com/ditto-assistant/ditto-subnet/pull/194),
  [`1b5f9c4`](https://github.com/ditto-assistant/ditto-subnet/commit/1b5f9c4798c47c405cb9b951e70012e5dd79bac5))


## v0.20.2 (2026-07-21)

### Bug Fixes

- Repin dittobench api ([#203](https://github.com/ditto-assistant/ditto-subnet/pull/203),
  [`d6ec1d7`](https://github.com/ditto-assistant/ditto-subnet/commit/d6ec1d7e63fee5d2a81d94c52121623cf65a903d))

### Chores

- **docs**: Define coldkey-level emission contract
  ([#201](https://github.com/ditto-assistant/ditto-subnet/pull/201),
  [`b78996a`](https://github.com/ditto-assistant/ditto-subnet/commit/b78996a4f59d085f0a9863aeeda8bacf9bb34773))


## v0.20.1 (2026-07-21)

### Bug Fixes

- Repin dittobench api ([#200](https://github.com/ditto-assistant/ditto-subnet/pull/200),
  [`306e30a`](https://github.com/ditto-assistant/ditto-subnet/commit/306e30a1b69db7bb9e1dd9e2b24545da2e7db75b))

### Chores

- **ci**: Pipeline the release + add a deploy-time compose gate
  ([#193](https://github.com/ditto-assistant/ditto-subnet/pull/193),
  [`200dea4`](https://github.com/ditto-assistant/ditto-subnet/commit/200dea40acf89082b07dd82c9ec4d9d808f1ab76))

- **tests**: Correct dns_opt terminology
  ([#199](https://github.com/ditto-assistant/ditto-subnet/pull/199),
  [`353f372`](https://github.com/ditto-assistant/ditto-subnet/commit/353f372f911ad0aacff505be87c52f760327972d))


## v0.20.0 (2026-07-20)

### Features

- **validator**: Report failed tickets for reissue + per-run token progress
  ([#197](https://github.com/ditto-assistant/ditto-subnet/pull/197),
  [`f9ddd09`](https://github.com/ditto-assistant/ditto-subnet/commit/f9ddd09f33036071d9fac6537693ef4d0efa1567))


## v0.19.4 (2026-07-20)

### Bug Fixes

- Repin dittobench api ([#196](https://github.com/ditto-assistant/ditto-subnet/pull/196),
  [`7565620`](https://github.com/ditto-assistant/ditto-subnet/commit/75656201927aa86acca79d7c37741d95d8ae60a0))


## v0.19.3 (2026-07-20)

### Bug Fixes

- **deps**: Require bittensor >= 10.3.0
  ([#195](https://github.com/ditto-assistant/ditto-subnet/pull/195),
  [`2421378`](https://github.com/ditto-assistant/ditto-subnet/commit/24213789e2ef643a806a3b8b95b1cacba1ae4b05))


## v0.19.2 (2026-07-20)

### Bug Fixes

- **compose**: Move host.docker.internal mapping to sandbox-docker (netns owner)
  ([#192](https://github.com/ditto-assistant/ditto-subnet/pull/192),
  [`67eb397`](https://github.com/ditto-assistant/ditto-subnet/commit/67eb397485328b9a647353902ea3c1ff285f9753))


## v0.19.1 (2026-07-20)

### Bug Fixes

- **scorer**: Resolve host.docker.internal so the relay preflight reaches the model relay
  ([#191](https://github.com/ditto-assistant/ditto-subnet/pull/191),
  [`0a74ab3`](https://github.com/ditto-assistant/ditto-subnet/commit/0a74ab351da9b7dd77bd39c49180ed465286348e))


## v0.19.0 (2026-07-20)

### Features

- **progress**: Granular generating_dataset / starting_harness stages
  ([#190](https://github.com/ditto-assistant/ditto-subnet/pull/190),
  [`03d4f0e`](https://github.com/ditto-assistant/ditto-subnet/commit/03d4f0e60b2e6acb0808ff33139380e1f6ba5966))


## v0.18.4 (2026-07-20)

### Bug Fixes

- Repin dittobench api ([#187](https://github.com/ditto-assistant/ditto-subnet/pull/187),
  [`0e8bca9`](https://github.com/ditto-assistant/ditto-subnet/commit/0e8bca982049a488cc390bc52eca4990e3d04e92))


## v0.18.3 (2026-07-20)

### Bug Fixes

- **sandbox**: Stop the maintenance loop from deleting the ditto-sandbox network
  ([#186](https://github.com/ditto-assistant/ditto-subnet/pull/186),
  [`89346bd`](https://github.com/ditto-assistant/ditto-subnet/commit/89346bd227253fb2848b848098862e6d9d6f450b))


## v0.18.2 (2026-07-20)

### Bug Fixes

- Recover transient paid uploads ([#184](https://github.com/ditto-assistant/ditto-subnet/pull/184),
  [`5213165`](https://github.com/ditto-assistant/ditto-subnet/commit/5213165436a0dd4e1935c872cf07d22534cb9d9d))


## v0.18.1 (2026-07-20)

### Bug Fixes

- Repin dittobench api ([#185](https://github.com/ditto-assistant/ditto-subnet/pull/185),
  [`ffa9b43`](https://github.com/ditto-assistant/ditto-subnet/commit/ffa9b436b9d45d8becf82af42071b290e89876fe))


## v0.18.0 (2026-07-19)

### Chores

- Describe the threshold-gated single-version ledger in weights
  ([#181](https://github.com/ditto-assistant/ditto-subnet/pull/181),
  [`7131cc9`](https://github.com/ditto-assistant/ditto-subnet/commit/7131cc93fe9027168284b1936619e323878db202))

- **docs**: Compress FULL-STACK-UPDATES.md into a trust/transaction reference
  ([#182](https://github.com/ditto-assistant/ditto-subnet/pull/182),
  [`a79b5e2`](https://github.com/ditto-assistant/ditto-subnet/commit/a79b5e2f23d4a7488f03acca46d90afe857fc320))

### Features

- **validator**: Release 100% of miner emission (remove the 80% burn)
  ([#183](https://github.com/ditto-assistant/ditto-subnet/pull/183),
  [`f56ef83`](https://github.com/ditto-assistant/ditto-subnet/commit/f56ef838f1df47fd73edd3a0398d3767cf58b158))


## v0.17.0 (2026-07-19)

### Features

- Accept bench_version 4 and repin the scorer
  ([#180](https://github.com/ditto-assistant/ditto-subnet/pull/180),
  [`6d5eddc`](https://github.com/ditto-assistant/ditto-subnet/commit/6d5eddc91407e84b797e109839fcf3fccf9bd813))


## v0.16.3 (2026-07-19)

### Bug Fixes

- Fold platform-authoritative hybrid scores
  ([#178](https://github.com/ditto-assistant/ditto-subnet/pull/178),
  [`ac9b6d6`](https://github.com/ditto-assistant/ditto-subnet/commit/ac9b6d6d7251ffb3fa79d5237d1064679257725b))


## v0.16.2 (2026-07-19)

### Bug Fixes

- Repin dittobench runtime hotfix ([#177](https://github.com/ditto-assistant/ditto-subnet/pull/177),
  [`dd9fddc`](https://github.com/ditto-assistant/ditto-subnet/commit/dd9fddc2b6dd8dd8ae7b189d07ad435d0e3c1ba1))


## v0.16.1 (2026-07-19)

### Bug Fixes

- Report verified source scorer versions
  ([#176](https://github.com/ditto-assistant/ditto-subnet/pull/176),
  [`6a2f5b6`](https://github.com/ditto-assistant/ditto-subnet/commit/6a2f5b6ac74cf1bf233c8a72e4705d4978ba061e))


## v0.16.0 (2026-07-19)

### Features

- Enforce benchmark v3 screened-image contract
  ([#175](https://github.com/ditto-assistant/ditto-subnet/pull/175),
  [`2da1e4b`](https://github.com/ditto-assistant/ditto-subnet/commit/2da1e4b5fcf63a11b60b276228a8004c9c11d40e))


## v0.15.0 (2026-07-19)

### Features

- **validator**: Signed per-component stack health (heartbeat protocol 9)
  ([#174](https://github.com/ditto-assistant/ditto-subnet/pull/174),
  [`cde5fff`](https://github.com/ditto-assistant/ditto-subnet/commit/cde5fff591b0b39811362bed0a9f4e6f164a6fb5))


## v0.14.4 (2026-07-19)

### Bug Fixes

- **validator**: Fail closed on an unexpected benchmark version
  ([#171](https://github.com/ditto-assistant/ditto-subnet/pull/171),
  [`57b9359`](https://github.com/ditto-assistant/ditto-subnet/commit/57b9359956bf5ce967963d48bf6ce39f8d5a9f34))

### Chores

- **docs**: Cut operator guides back to setup essentials
  ([#170](https://github.com/ditto-assistant/ditto-subnet/pull/170),
  [`aeb79c1`](https://github.com/ditto-assistant/ditto-subnet/commit/aeb79c1b55261e9bf3711d266d65ef587a2b18e7))

- **tests**: Pin legacy confirmation regression
  ([#169](https://github.com/ditto-assistant/ditto-subnet/pull/169),
  [`8a7aee0`](https://github.com/ditto-assistant/ditto-subnet/commit/8a7aee052f6f9695d1f919509a3d9256c7137578))


## v0.14.3 (2026-07-19)

### Bug Fixes

- Keep validator rescoring lease-bound
  ([#168](https://github.com/ditto-assistant/ditto-subnet/pull/168),
  [`108e304`](https://github.com/ditto-assistant/ditto-subnet/commit/108e30423dd68775511e116cb4e883407ecbe47f))


## v0.14.2 (2026-07-19)

### Bug Fixes

- Pass protocol to native arm smoke
  ([#167](https://github.com/ditto-assistant/ditto-subnet/pull/167),
  [`08581ad`](https://github.com/ditto-assistant/ditto-subnet/commit/08581ad8b914876ba5cad747528504e233f20302))

### Chores

- Document safe stack updater migration
  ([#163](https://github.com/ditto-assistant/ditto-subnet/pull/163),
  [`0a902d9`](https://github.com/ditto-assistant/ditto-subnet/commit/0a902d9a84ddf431bb3f3b3b88a3f116c92a838c))


## v0.14.1 (2026-07-19)

### Bug Fixes

- Classify sandbox resource exhaustion as infrastructure
  ([#156](https://github.com/ditto-assistant/ditto-subnet/pull/156),
  [`e796c7c`](https://github.com/ditto-assistant/ditto-subnet/commit/e796c7c19e315a236f1eef616350513e360f1328))


## v0.14.0 (2026-07-19)

### Features

- Mirror v3 audit fields + fetch, sign, and publish run transcripts
  ([#155](https://github.com/ditto-assistant/ditto-subnet/pull/155),
  [`4c3c79e`](https://github.com/ditto-assistant/ditto-subnet/commit/4c3c79e68e7fdab85b1b7abb405ac1bf7ba4da67))


## v0.13.0 (2026-07-19)

### Features

- Negotiate DittoBench v3 scorer capability
  ([#160](https://github.com/ditto-assistant/ditto-subnet/pull/160),
  [`236ebab`](https://github.com/ditto-assistant/ditto-subnet/commit/236ebab889da0d6443dd1af2282e0e176d03bb1f))


## v0.12.0 (2026-07-19)

### Features

- Bench screened Docker images on validators
  ([#154](https://github.com/ditto-assistant/ditto-subnet/pull/154),
  [`6559112`](https://github.com/ditto-assistant/ditto-subnet/commit/655911283d97fb9e161215bbbf6a2c7f4058a5f3))


## v0.11.0 (2026-07-19)

### Features

- Bind managed scorer benchmark capabilities
  ([#159](https://github.com/ditto-assistant/ditto-subnet/pull/159),
  [`cd670af`](https://github.com/ditto-assistant/ditto-subnet/commit/cd670afef0044a8cec88a4bc24ca7de2287ff216))


## v0.10.3 (2026-07-19)

### Bug Fixes

- Harden updater and native release smoke
  ([#166](https://github.com/ditto-assistant/ditto-subnet/pull/166),
  [`9ea0090`](https://github.com/ditto-assistant/ditto-subnet/commit/9ea0090abe7a376f0ebe0180dbcd8acd0f5d1db0))


## v0.10.2 (2026-07-19)

### Bug Fixes

- Allow updater signature cache writes
  ([#164](https://github.com/ditto-assistant/ditto-subnet/pull/164),
  [`f2e7ef3`](https://github.com/ditto-assistant/ditto-subnet/commit/f2e7ef3546b2b1f12b4db1896c22a99c92e279a1))

### Chores

- **.github/workflows**: Migrate workflows to Blacksmith runners
  ([#165](https://github.com/ditto-assistant/ditto-subnet/pull/165),
  [`97bc902`](https://github.com/ditto-assistant/ditto-subnet/commit/97bc9029c214b62c1712dff60a028d0036a5254b))


## v0.10.1 (2026-07-19)

### Bug Fixes

- Validate stack descriptors from canonical staging
  ([#162](https://github.com/ditto-assistant/ditto-subnet/pull/162),
  [`83c635e`](https://github.com/ditto-assistant/ditto-subnet/commit/83c635e169ce769d6f65597c4e06304669f33860))


## v0.10.0 (2026-07-19)

### Features

- Update the complete validator stack from GHCR
  ([#158](https://github.com/ditto-assistant/ditto-subnet/pull/158),
  [`f9254d9`](https://github.com/ditto-assistant/ditto-subnet/commit/f9254d9dc24d0021f86c35123d99175e3ebbf66d))


## v0.9.6 (2026-07-16)

### Bug Fixes

- Restore updater digest aliases ([#153](https://github.com/ditto-assistant/ditto-subnet/pull/153),
  [`6c19207`](https://github.com/ditto-assistant/ditto-subnet/commit/6c19207c40927fa7d0648eea6445bd28d208245f))


## v0.9.5 (2026-07-16)

### Bug Fixes

- Harden validator updater host context
  ([#151](https://github.com/ditto-assistant/ditto-subnet/pull/151),
  [`e4df9b6`](https://github.com/ditto-assistant/ditto-subnet/commit/e4df9b6206d04236839f2b82f55a456a3ed2f5bb))


## v0.9.4 (2026-07-16)

### Bug Fixes

- Sign validator ledger requests ([#149](https://github.com/ditto-assistant/ditto-subnet/pull/149),
  [`97719eb`](https://github.com/ditto-assistant/ditto-subnet/commit/97719ebf4476e3a1abf1d9d9b52b0593b8c13fb0))


## v0.9.3 (2026-07-16)

### Bug Fixes

- Allow heartbeat protocol upgrades
  ([#150](https://github.com/ditto-assistant/ditto-subnet/pull/150),
  [`22af669`](https://github.com/ditto-assistant/ditto-subnet/commit/22af669c35ba04689648c97056bba3a0e1b6f0b6))

- Exclude deregistered miners from weight fold
  ([#146](https://github.com/ditto-assistant/ditto-subnet/pull/146),
  [`1bc4ce9`](https://github.com/ditto-assistant/ditto-subnet/commit/1bc4ce9466625badbd98387eaf053f9d88cf9e33))


## v0.9.2 (2026-07-16)

### Bug Fixes

- Sign validator artifact requests
  ([#148](https://github.com/ditto-assistant/ditto-subnet/pull/148),
  [`5550547`](https://github.com/ditto-assistant/ditto-subnet/commit/5550547f5c8e8073b765683d8aaa44bc107a23e6))

### Chores

- **docs**: Condense validator getting-started guide
  ([#141](https://github.com/ditto-assistant/ditto-subnet/pull/141),
  [`961fc4d`](https://github.com/ditto-assistant/ditto-subnet/commit/961fc4d3207ab74f42d87b2c98d1d9eeb2a40988))


## v0.9.1 (2026-07-15)

### Bug Fixes

- Align weight updates with chain cadence
  ([#145](https://github.com/ditto-assistant/ditto-subnet/pull/145),
  [`a3f71c6`](https://github.com/ditto-assistant/ditto-subnet/commit/a3f71c613a6d01d5eadba1fcc0293d12721a6996))

- Smoke-test each validator image architecture
  ([#143](https://github.com/ditto-assistant/ditto-subnet/pull/143),
  [`37424cc`](https://github.com/ditto-assistant/ditto-subnet/commit/37424ccd9687712b18f259fb428c8cdab5408209))


## v0.9.0 (2026-07-15)

### Features

- Reduce KOTH margin to 2% and make the dethrone band noise-aware
  ([#142](https://github.com/ditto-assistant/ditto-subnet/pull/142),
  [`f4be7ac`](https://github.com/ditto-assistant/ditto-subnet/commit/f4be7acecb213c08c3d1561d2b631d2aad835900))


## v0.8.0 (2026-07-15)

### Features

- Add safe validator auto-updates ([#130](https://github.com/ditto-assistant/ditto-subnet/pull/130),
  [`13235ff`](https://github.com/ditto-assistant/ditto-subnet/commit/13235fff55e813242d92e16360cfeea05dc5e0c7))

- Expose agent submission versions
  ([#140](https://github.com/ditto-assistant/ditto-subnet/pull/140),
  [`215a451`](https://github.com/ditto-assistant/ditto-subnet/commit/215a4514bb205109e2fdf04d40b5f8ee95eb0f53))


## v0.7.5 (2026-07-15)

### Bug Fixes

- Restore Pylon hotkey access and production burn targeting
  ([#139](https://github.com/ditto-assistant/ditto-subnet/pull/139),
  [`c43c0cb`](https://github.com/ditto-assistant/ditto-subnet/commit/c43c0cbc8d7c352feb023abbb93b5e0460ae0526))


## v0.7.4 (2026-07-15)

### Bug Fixes

- Prune sandbox Docker data ([#138](https://github.com/ditto-assistant/ditto-subnet/pull/138),
  [`b34c8f0`](https://github.com/ditto-assistant/ditto-subnet/commit/b34c8f03e97056163e703488c210647d1625e8af))


## v0.7.3 (2026-07-15)

### Bug Fixes

- Decouple weight updates from scoring sweeps
  ([#137](https://github.com/ditto-assistant/ditto-subnet/pull/137),
  [`30fd379`](https://github.com/ditto-assistant/ditto-subnet/commit/30fd379e4fe29d6842efe5e58201a97194578d55))

### Chores

- Remove private screener dependency authentication
  ([#136](https://github.com/ditto-assistant/ditto-subnet/pull/136),
  [`8a821f7`](https://github.com/ditto-assistant/ditto-subnet/commit/8a821f72d3d280d35022383996d43a9c1577ecaa))


## v0.7.2 (2026-07-15)

### Bug Fixes

- Use curl for sandbox embedding healthcheck
  ([#133](https://github.com/ditto-assistant/ditto-subnet/pull/133),
  [`eab7ca8`](https://github.com/ditto-assistant/ditto-subnet/commit/eab7ca85238cccfb1bd40e6594a4d8726b6b0661))

- **release**: Authenticate private dependency build
  ([#135](https://github.com/ditto-assistant/ditto-subnet/pull/135),
  [`c937ae4`](https://github.com/ditto-assistant/ditto-subnet/commit/c937ae43e95df6b8a2d1c029b543611a88797770))

### Chores

- **ci**: Authenticate private dependency install
  ([#134](https://github.com/ditto-assistant/ditto-subnet/pull/134),
  [`dd00bf8`](https://github.com/ditto-assistant/ditto-subnet/commit/dd00bf89254790860fc0ee3d168fe684d1b625a9))


## v0.7.1 (2026-07-15)

### Bug Fixes

- Preflight validator embedding route before leasing
  ([#132](https://github.com/ditto-assistant/ditto-subnet/pull/132),
  [`aae4bae`](https://github.com/ditto-assistant/ditto-subnet/commit/aae4baee5c432de1c27b48ce283b144097272d8c))


## v0.7.0 (2026-07-14)

### Features

- Show screening reasons in miner status
  ([#131](https://github.com/ditto-assistant/ditto-subnet/pull/131),
  [`0b59d46`](https://github.com/ditto-assistant/ditto-subnet/commit/0b59d46d7ca2ffdb2c84edf5336fd79b17042361))


## v0.6.6 (2026-07-14)

### Bug Fixes

- Report durable weight telemetry status
  ([#129](https://github.com/ditto-assistant/ditto-subnet/pull/129),
  [`dc54030`](https://github.com/ditto-assistant/ditto-subnet/commit/dc540308613ed038f03862829a23e01829e2026d))


## v0.6.5 (2026-07-14)

### Bug Fixes

- Keep weights running on job poll failure
  ([#128](https://github.com/ditto-assistant/ditto-subnet/pull/128),
  [`a218f80`](https://github.com/ditto-assistant/ditto-subnet/commit/a218f80c9fc7bd8938d294690b2e466556b018d0))

### Chores

- Define cheating for miners ([#127](https://github.com/ditto-assistant/ditto-subnet/pull/127),
  [`43c7dbd`](https://github.com/ditto-assistant/ditto-subnet/commit/43c7dbd58c5b06c7737fed2154b2137178cdaced))


## v0.6.4 (2026-07-14)

### Bug Fixes

- Support external validator Compose builds
  ([#126](https://github.com/ditto-assistant/ditto-subnet/pull/126),
  [`2c83860`](https://github.com/ditto-assistant/ditto-subnet/commit/2c8386013d257ebb52e4897c42b713f7c9129885))


## v0.6.3 (2026-07-14)

### Bug Fixes

- Report isolated validator container health
  ([#124](https://github.com/ditto-assistant/ditto-subnet/pull/124),
  [`6597f56`](https://github.com/ditto-assistant/ditto-subnet/commit/6597f56170fbbf9db3d7249b3209dcc1a81556bf))


## v0.6.2 (2026-07-14)

### Bug Fixes

- Extend validator benchmark timeout to 75 minutes
  ([#125](https://github.com/ditto-assistant/ditto-subnet/pull/125),
  [`22121f7`](https://github.com/ditto-assistant/ditto-subnet/commit/22121f776741b6aaab4d9f189d9daef9520c5f93))


## v0.6.1 (2026-07-14)

### Bug Fixes

- Point miner CLI at production API
  ([#123](https://github.com/ditto-assistant/ditto-subnet/pull/123),
  [`402545b`](https://github.com/ditto-assistant/ditto-subnet/commit/402545ba583d0057a733271f5641c9adb9be622a))


## v0.6.0 (2026-07-14)

### Chores

- Remove extracted screener runtime
  ([#120](https://github.com/ditto-assistant/ditto-subnet/pull/120),
  [`ab66cc2`](https://github.com/ditto-assistant/ditto-subnet/commit/ab66cc22d7383eb2d1379bc39ed5e9bc396c1557))

### Features

- Report privacy-safe benchmark progress
  ([#121](https://github.com/ditto-assistant/ditto-subnet/pull/121),
  [`d783d80`](https://github.com/ditto-assistant/ditto-subnet/commit/d783d800e1a35f69684a0685cf963461cc104e0a))


## v0.5.0 (2026-07-14)

### Features

- Report privacy-safe fleet system health
  ([#119](https://github.com/ditto-assistant/ditto-subnet/pull/119),
  [`ec80571`](https://github.com/ditto-assistant/ditto-subnet/commit/ec8057163c5b1f2ad87717234c124f2383ec1e52))


## v0.4.3 (2026-07-14)

### Bug Fixes

- Cancel timed-out validator benchmarks
  ([#122](https://github.com/ditto-assistant/ditto-subnet/pull/122),
  [`b837419`](https://github.com/ditto-assistant/ditto-subnet/commit/b8374198006a36ec19d171cab0ff4a649d458ee5))


## v0.4.2 (2026-07-14)

### Bug Fixes

- Require screening policy handshake
  ([#116](https://github.com/ditto-assistant/ditto-subnet/pull/116),
  [`2ee244b`](https://github.com/ditto-assistant/ditto-subnet/commit/2ee244ba6edce0880907ab27983cdf75a4c8970b))


## v0.4.1 (2026-07-14)

### Bug Fixes

- Temporarily disable model canary
  ([#115](https://github.com/ditto-assistant/ditto-subnet/pull/115),
  [`83acde6`](https://github.com/ditto-assistant/ditto-subnet/commit/83acde695cf13475aeb235a0d84086216cd71568))


## v0.4.0 (2026-07-14)

### Features

- Report active screening and scoring work
  ([#114](https://github.com/ditto-assistant/ditto-subnet/pull/114),
  [`c22bc80`](https://github.com/ditto-assistant/ditto-subnet/commit/c22bc8024c3fb2d3589a19828e4ce36b1b849990))


## v0.3.0 (2026-07-14)

### Features

- Define leased screening attempts
  ([#113](https://github.com/ditto-assistant/ditto-subnet/pull/113),
  [`92045cb`](https://github.com/ditto-assistant/ditto-subnet/commit/92045cbc7afb88d3ce29a6f6c1ef09196094c780))


## v0.2.2 (2026-07-14)

### Bug Fixes

- Probe screener harness inside isolated network
  ([#112](https://github.com/ditto-assistant/ditto-subnet/pull/112),
  [`054063b`](https://github.com/ditto-assistant/ditto-subnet/commit/054063b35f4eb618a30d7ff14a15036693013831))


## v0.2.1 (2026-07-14)

### Bug Fixes

- Repair canary networking and bump screening policy
  ([#111](https://github.com/ditto-assistant/ditto-subnet/pull/111),
  [`48c54de`](https://github.com/ditto-assistant/ditto-subnet/commit/48c54de7934c5b52396ec9cff14b2b520d0bdf1a))


## v0.2.0 (2026-07-14)

### Bug Fixes

- Configure release git identity ([#108](https://github.com/ditto-assistant/ditto-subnet/pull/108),
  [`4db33f0`](https://github.com/ditto-assistant/ditto-subnet/commit/4db33f0f81b3aec044de058201f3072ed374f814))

- Fetch release history before bootstrapping
  ([#106](https://github.com/ditto-assistant/ditto-subnet/pull/106),
  [`3890f08`](https://github.com/ditto-assistant/ditto-subnet/commit/3890f084f306cea198d0b61b36d87310094d428d))

### Features

- Automate semantic releases ([#105](https://github.com/ditto-assistant/ditto-subnet/pull/105),
  [`8fb0424`](https://github.com/ditto-assistant/ditto-subnet/commit/8fb042466d6bfc98af8d0d210fc9faa0d1f51df9))


## v0.1.0 (2026-07-14)

- Initial Release
