"""Codex launch parameters and native agents from the same verified role sources."""
import json
import re


EFFORTS = ("low", "medium", "high", "xhigh")
GUARD = (
    "Работай только исполнителем в границах поручения. Сверь корень и окружение с брифом. "
    "Сохраняй запреты и режим чтения. Не делегируй, не создавай коммитов, не публикуй, не открывай чаты. "
    "При нехватке разрешений верни ведущему, что осталось непроверенным. "
    "Отчёт по форме роли, обычно до 15 строк с ID и ссылками."
)


def catalog(core, profile):
    result = {}
    for repo, source in ((core, core / "adapters/codex/agents"), (profile, profile / "plugin/agents")):
        if json.loads((repo / "profile.json").read_text(encoding="utf-8")).get("codex_roles") is not True:
            raise ValueError(f"Codex roles not enabled in {repo.name}")
        path = repo / "adapters/codex/roles.json"
        roles = json.loads(path.read_text(encoding="utf-8"))
        if not roles or set(roles) != {p.stem for p in source.glob("*.md")}:
            raise ValueError(f"Codex roles and Markdown differ in {repo.name}")
        for role, policy in roles.items():
            if (not re.fullmatch(r"[a-z][a-z0-9-]*", role) or role in result
                    or set(policy) - {"model", "effort", "complex"}
                    or not re.fullmatch(r"gpt-[a-z0-9.-]+", policy["model"])
                    or policy["effort"] not in EFFORTS):
                raise ValueError(f"Invalid or duplicate Codex role: {role}")
            if "complex" in policy and EFFORTS.index(policy["complex"]) <= EFFORTS.index(policy["effort"]):
                raise ValueError(f"Expected higher reasoning effort: {role}")
            result[role] = (policy, source / (role + ".md"))
    return result


def launch(roles, role, complex_task=False):
    if role not in roles:
        raise ValueError(f"Unknown Codex role: {role}")
    policy, path = roles[role]
    elevated = complex_task and "complex" in policy
    effort = policy["complex" if elevated else "effort"]
    return {"name": role + ("-" + effort if elevated else ""), "model": policy["model"],
            "model_reasoning_effort": effort, "source": str(path), "guard": GUARD}


def agents(core, profile):
    import yaml

    roles = catalog(core, profile)
    names = set()
    for role, (policy, path) in roles.items():
        start, header, body = path.read_text(encoding="utf-8").split("---", 2)
        meta = yaml.safe_load(header)
        if start.strip() or meta["name"] != role or not meta["description"].strip() or not body.strip():
            raise ValueError(f"Invalid Codex source: {role}")
        for elevated in ([False, True] if "complex" in policy else [False]):
            fields = launch(roles, role, elevated)
            if fields["name"] in names:
                raise ValueError("Duplicate Codex agent name")
            names.add(fields["name"])
            del fields["source"]
            fields["description"] = (f"Усиленный {role} для сложных задач по правилам Codex."
                                     if elevated else meta["description"].strip().split(". ")[0])
            fields["developer_instructions"] = fields.pop("guard") + "\n\n" + body.strip()
            # JSON basic strings are TOML basic strings for these UTF-8 text fields.
            toml = "".join(f"{key} = {json.dumps(value, ensure_ascii=False)}\n"
                           for key, value in fields.items())
            yield fields, toml
