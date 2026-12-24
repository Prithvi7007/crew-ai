"""Portable, operator-installed Agent Skills registry. No network or execution."""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import yaml

NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
MAX_FILE = 128 * 1024
MAX_PACKAGE = 2 * 1024 * 1024

class SkillError(ValueError):
    pass

def _read(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_FILE:
        raise SkillError("Skill document unavailable or exceeds size limit")
    return path.read_bytes()

def _manifest(path):
    raw = _read(path).decode("utf-8")
    match = re.match(r"\A---\r?\n(.*?)\r?\n---\r?\n(.*)\Z", raw, re.S)
    if not match:
        raise SkillError("SKILL.md needs YAML frontmatter")
    if len(match[1]) > 8192:
        raise SkillError("Skill metadata exceeds size limit")
    # Avoid YAML references/alias expansion; metadata is simple text.
    if any(isinstance(t, (yaml.tokens.AliasToken, yaml.tokens.AnchorToken)) for t in yaml.scan(match[1])):
        raise SkillError("Skill metadata cannot use YAML aliases")
    data = yaml.safe_load(match[1])
    if not isinstance(data, dict):
        raise SkillError("Invalid skill metadata")
    name, description = data.get("name"), data.get("description")
    if not isinstance(name, str) or len(name) > 64 or not NAME.fullmatch(name):
        raise SkillError("Invalid skill name")
    if not isinstance(description, str) or not description.strip() or len(description) > 1024:
        raise SkillError("Invalid skill description")
    return name, description, match[2]

def package_digest(directory):
    """Pin every file, including non-executable assets. Reject symlinks."""
    if directory.is_symlink() or not directory.is_dir():
        raise SkillError("Skill package unavailable")
    h = hashlib.sha256()
    total = 0
    for path in sorted(directory.rglob("*")):
        if path.is_symlink():
            raise SkillError("Symlinks are not permitted in skills")
        if path.is_dir():
            continue
        body = _read(path)
        total += len(body)
        if total > MAX_PACKAGE:
            raise SkillError("Skill package exceeds size limit")
        relative = path.relative_to(directory).as_posix().encode()
        h.update(len(relative).to_bytes(4, "big") + relative)
        h.update(len(body).to_bytes(8, "big") + body)
    return h.hexdigest()

@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    version: str
    digest: str
    directory: Path

    def metadata(self):
        return {"name": self.name, "description": self.description,
                "version": self.version, "sha256": self.digest}

    def activate(self):
        if package_digest(self.directory) != self.digest:
            raise SkillError("Skill content changed; reinstall verified package")
        name, _, body = _manifest(self.directory / "SKILL.md")
        if name != self.name:
            raise SkillError("Skill identity changed")
        refs = [p.relative_to(self.directory).as_posix() for p in sorted(self.directory.rglob("*"))
                if p.is_file() and p.relative_to(self.directory).parts[0] == "references"
                and p.suffix.lower() in (".md", ".txt", ".json", ".yaml", ".yml")]
        return {**self.metadata(), "instructions": body, "references": refs}

    def reference(self, name):
        if not isinstance(name, str):
            raise SkillError("Invalid reference path")
        parts = Path(name).parts
        if len(parts) < 2 or parts[0] != "references" or any(x in (".", "..") for x in parts):
            raise SkillError("Only package references may be read")
        path = self.directory.joinpath(*parts)
        if path.suffix.lower() not in (".md", ".txt", ".json", ".yaml", ".yml"):
            raise SkillError("Reference must be a supported textual document")
        if package_digest(self.directory) != self.digest:
            raise SkillError("Skill content changed; reinstall verified package")
        return {**self.metadata(), "path": name, "text": _read(path).decode("utf-8")}

class Registry:
    """Explicit trusted index installed by the operator, scoped to a project.
    Consumers can share this module and package format without sharing secrets,
    connector grants, or conversation state.
    """
    def __init__(self, roots, project):
        self.skills = {}
        for root in roots:
            root = Path(root)
            if not root.exists():
                continue
            if root.is_symlink():
                raise SkillError("Skill registry cannot be a symlink")
            index = json.loads(_read(root / "registry.json"))
            if index.get("schema") != 1 or not isinstance(index.get("skills"), list):
                raise SkillError("Invalid skill registry")
            for row in index["skills"]:
                if row.get("enabled") is not True:
                    continue
                projects = row.get("projects", [])
                if "*" not in projects and project not in projects:
                    continue
                name, version, digest = row["name"], row["version"], row["sha256"]
                if not isinstance(name, str) or len(name) > 64 or not NAME.fullmatch(name) or not isinstance(version, str) or not VERSION.fullmatch(version):
                    raise SkillError("Invalid installed skill identity")
                path = root / name / version
                if (root / name).is_symlink() or path.is_symlink():
                    raise SkillError("Skill path cannot be a symlink")
                actual, desc, _ = _manifest(path / "SKILL.md")
                if actual != name or package_digest(path) != digest:
                    raise SkillError("Installed skill identity or digest mismatch")
                if name in self.skills:
                    raise SkillError("Duplicate enabled skill name")
                self.skills[name] = Skill(name, desc, version, digest, path)

    def metadata(self):
        return [self.skills[n].metadata() for n in sorted(self.skills)]

    def get(self, name):
        if name not in self.skills:
            raise SkillError("Skill not installed or enabled for this project")
        return self.skills[name]

def tool_schemas():
    def schema(name, description, properties):
        return {"type":"function","function":{"name":name,"description":description,
                "parameters":{"type":"object","properties":properties,"required":list(properties),
                              "additionalProperties":False}}}
    string={"type":"string"}
    return [
        schema("skill_search","List metadata for installed trusted skills to identify relevant guidance.",{}),
        schema("skill_activate","Read an installed skill's versioned guidance when useful to the user task.",{"name":string}),
        schema("skill_read_reference","Read a textual reference from a skill already activated in this run.",{"name":string,"path":string}),
    ]
