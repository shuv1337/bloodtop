# Fork boundary

- Canonical name/package/executable: bloodtop. This is a maintenance fork, not a rebrand.
- Upstream: https://github.com/sauryagur/bloodtop, main at 710392e296b282009648eedf80eb1c875e10b855. Installed baseline v0.5.1: ec7c617be60ea3eeefe48defc39135ed84ed8f2c.
- Origin: https://github.com/shuv1337/bloodtop. Keep upstream for sync. Preserve MIT license, history and attribution. Review upstream changes before integration.
- Preserve command, XDG_CONFIG_HOME/bloodtop/config.json, custom themes, preset files, CLI behavior and controls. Add an explicit compatibility mode rather than silently changing shortcuts. Read-only btop config import; do not modify btop settings.
- Reference target: aristocratos/btop v1.4.8 public behavior/documentation; independently implement in Blood, no copying GPL implementation into MIT fork.
- No default-keybinding or installed-binary change until candidate qualification.
