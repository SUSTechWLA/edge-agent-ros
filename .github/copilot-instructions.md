# Edge Agent ROS — GitHub Copilot & IDE AI Coding Instructions

All AI coding assistants operating in this repository **MUST** strictly follow [`AGENTS.md`](../AGENTS.md), [`docs/engineering-governance.md`](../docs/engineering-governance.md), and [`docs/plugin-development.md`](../docs/plugin-development.md).

## Non-Negotiable Repository Rules

1. **SDD-First Contract Workflow**: Every non-doc change (`src/`, `agent/`, `ros_adapter/`, `navigation/`, `exploration/`, `calibration/`, `perception/`, `console/`, `compose/`, `plugins/`, `capabilities/`, `scripts/`, `tests/`) MUST add or update the `## 变更记录` section of the corresponding `docs/specs/SDD-NNN-slug.md` with testable `AC-1..N` criteria. Verify with `python3 scripts/check_sdd.py --base main`.
2. **Root Directory 9-File Discipline (`SDD-062`)**: Keep the repository root strictly limited to the 9 governed files (`.dockerignore`, `.gitattributes`, `.gitignore`, `AGENTS.md`, `CHANGELOG.md`, `CONTRIBUTING.md`, `README.md`, `compose.yaml`, `compose.hardware.yaml`). Place Compose overlays under `compose/*.yaml` and documentation under `docs/`.
3. **One-Way Package Boundaries (`SDD-049`)**:
   - `edge_contracts/` uses Python stdlib ONLY (zero external/ROS/module imports).
   - `agent/kernel/` imports stdlib + `edge_contracts/` ONLY.
   - Plugins/providers never cross-import another provider's private ledger. Verify with `python3 tests/test_package_boundaries.py -v`.
4. **Embodied Safety & Hardware/SLAM Decoupling (`SDD-067` / `SDD-069`)**:
   - Publishing an `EventBus` event or returning HTTP `200` NEVER grants physical motion authority; `SUCCEEDED` requires an independent post-execute witness (`verify.*` or `edge_core` stop-witness).
   - Keep upper Agent/Exploration/Navigation layers agnostic of concrete SLAM nodes (`BaseSlamAdapter`, `INDOOR_ODOM_HOLD`) and robot chassis drivers (`BaseRosControlAdapter`).
   - Keep pure algorithmic logic free of top-level `import rclpy` so host unit tests run without ROS containers.
5. **Branch & SemVer Tag Governance**:
   - Maintain `main` as the single permanent branch; deploy edge boards via immutable multi-stage ARM64 OCI releases (`docker/Dockerfile.orin-runtime`, `scripts/orin_oci_release.py`, `scripts/orin_site_deploy.sh`) instead of the retired `deploy/robot` source branch. Use short-lived `feat/sdd-NNN-slug`, `fix/sdd-NNN-slug`, or `docs/slug` branches with Conventional Commit messages referencing `Spec: SDD-NNN`.
   - Annotated release tags `vMAJOR.MINOR.PATCH` MUST match `<version>` across all `src/**/package.xml` (`python3 scripts/check_release.py vX.Y.Z`). Major updates require Major tags (`v1.0.0`, `v2.0.0`, ...).
6. **Mandatory Verification & Handoff**:
   - Update `tests/test_selection.py` whenever adding new modules or cross-module dependencies.
   - Run `python3 tests/document_contract.py -v`, `python3 tests/repository_contract.py -v`, `python3 tests/test_package_boundaries.py -v`, `python3 scripts/check_sdd.py --base main`, and `git diff --check` before finishing.
   - Conclude every task with clickable links for: **`SDD → Implementation → AC Tests → Measured Evidence → Rollback Entry → Unverified Scope`**.
