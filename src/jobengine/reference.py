"""Reference data (read only): Skills Inventory, Term Map and Target Companies.

Loaded once per run. `lookup(term)` says whether a job requirement term is backed by a real
skill (Production or Hands-on) or by an Active Term Map row. Learning skills, Term Map rows
that are not Active, and rows whose Truthful equivalent is "(none)" never back a term.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from jobengine.settings import ROOT_DIR, Settings
from jobengine.sweep.normalize import canon, canon_company

if TYPE_CHECKING:
    from jobengine.notion_repo import NotionClient

FIXTURES = ROOT_DIR / "fixtures" / "reference"
OWNED_LEVELS = ("Production", "Hands-on")
NONE_EQUIVALENT = "(none)"


# Spellings postings use for the same word (20 Nov: NoFluffJobs' Motorola tag "Continous
# integration/Continous delivery").
SPELLINGS = {"continous": "continuous", "continious": "continuous", "virtualisation":
             "virtualization", "containerisation": "containerization",
             # ATS-01 (9 Dec): European postings use British spelling; the same keyword.
             "optimisation": "optimization", "organisation": "organization",
             "modernisation": "modernization",
             "automatisation": "automation", "authorisation": "authorization",
             "centre": "center", "licence": "license", "analyse": "analyze",
             "behaviour": "behavior", "standardisation": "standardization",
             "monitorisation": "monitoring", "programme": "program"}


def canon_term(term: str | None) -> str:
    """Canonical requirement term: "Terraform 1.5" -> "terraform", "CI/CD" -> "ci cd"."""
    tokens = [SPELLINGS.get(t, t) for t in canon(term).split()]
    return " ".join(t for t in tokens if not re.fullmatch(r"v?\d+", t))


# A requirement that names only a kind of skill (20 Nov audit: Motorola's "Scripting
# language" and "Continous integration/Continous delivery" were gaps although the Skills
# Inventory has Bash, Python and GitLab CI) is backed by your best owned skill of that
# Skills Inventory Category. Kinds with no clear skill (virtualization) are not here.
CATEGORY_TERMS = {
    "Scripting": ("scripting", "scripting language", "scripting languages", "shell scripting",
                  "scripting skills",
                  # ATS-03 (10 Dec, StepStone): a kind of skill your Bash and Python are
                  "scripting and automation", "automation scripting"),
    "CI/CD": ("ci cd", "ci cd tools", "ci cd pipeline", "ci cd pipelines",
              "continuous integration", "continuous delivery", "continuous deployment",
              "continuous integration continuous delivery",
              "continuous integration continuous deployment",
              "continuous integration and continuous delivery",
              "continuous integration and delivery"),
    "IaC": ("iac", "infrastructure as code",
            # ATS-03 (10 Dec, Booking.com): what your Ansible is
            "configuration management", "configuration management tools"),
    "Monitoring": ("monitoring", "observability", "monitoring tools",
                   "monitoring and alerting"),
    "Containers": ("containers", "containerization", "container orchestration"),
    "Version control": ("version control", "version control systems"),
    # AI-MIX-05 (8 Dec): DeepSeek wrote MongoDB's "major public cloud providers (AWS, Google
    # Cloud, Azure)" as one term, a gap although AWS is yours.
    "Cloud": ("public cloud", "public clouds", "public cloud provider",
              "public cloud providers", "major public cloud providers", "cloud provider",
              "cloud providers", "major cloud providers", "cloud platform", "cloud platforms",
              "public cloud platforms", "cloud computing", "hyperscalers", "hyperscaler"),
}
CATEGORY_OF = {term: category for category, terms in CATEGORY_TERMS.items() for term in terms}


# Words a posting puts around a tool name that do not change the tool: "MS Azure", "Linux
# OS", "Apache Kafka", "HashiCorp Vault". Only dropped when a word is left.
FILLER_WORDS = frozenset({"ms", "microsoft", "os", "operating", "system", "systems", "apache",
                          "hashicorp", "amazon",
                          # AI-MIX-06 (8 Dec): MongoDB's "Linux distributions" was a gap.
                          "distribution", "distributions", "distro", "distros"})
# Other names of the same thing, in canonical form.
SYNONYMS = {
    "amazon web services": "aws",
    "google cloud": "gcp",
    "google cloud platform": "gcp",
    "k8s": "kubernetes",
    "golang": "go",
}
# F26-09 (7 Dec, Full test 1 D-10, F-03, F-04): tools came out in lower case ("gcp",
# "python", "aws", "kubernetes Operators"): the canonical keys were shown as they are. The
# spelling to show for a canonical key; Go and Golang are one.
TOOL_NAMES = {
    "aws": "AWS", "gcp": "GCP", "azure": "Azure", "python": "Python", "bash": "Bash",
    "linux": "Linux", "kubernetes": "Kubernetes", "docker": "Docker", "helm": "Helm",
    "terraform": "Terraform", "ansible": "Ansible", "go": "Go", "golang": "Go",
    "argo cd": "Argo CD", "argocd": "Argo CD", "prometheus": "Prometheus",
    "grafana": "Grafana", "gitlab ci": "GitLab CI", "gitlab": "GitLab",
    "github actions": "GitHub Actions", "github": "GitHub", "jenkins": "Jenkins",
    "azure devops": "Azure DevOps", "powershell": "PowerShell",
    "cloudformation": "CloudFormation", "java": "Java", "kafka": "Kafka",
    "mongodb": "MongoDB", "postgresql": "PostgreSQL", "mysql": "MySQL", "redis": "Redis",
    "elasticsearch": "Elasticsearch", "datadog": "Datadog", "splunk": "Splunk",
    "dynatrace": "Dynatrace", "new relic": "New Relic", "istio": "Istio",
    "openshift": "OpenShift", "vmware": "VMware", "javascript": "JavaScript",
    "typescript": "TypeScript", "node js": "Node.js", "nodejs": "Node.js", "c#": "C#",
    "dotnet": ".NET", "net core": ".NET Core", "sql server": "SQL Server", "sql": "SQL",
    "snowflake": "Snowflake", "databricks": "Databricks", "spark": "Spark",
    "airflow": "Airflow", "rust": "Rust", "perl": "Perl", "pulumi": "Pulumi",
    "nomad": "Nomad", "consul": "Consul", "vault": "Vault", "bicep": "Bicep",
    "arm templates": "ARM templates", "azure cli": "Azure CLI", "servicenow": "ServiceNow",
    "selinux": "SELinux", "sap": "SAP", "salesforce": "Salesforce", "oracle": "Oracle",
    "power bi": "Power BI", "ruby": "Ruby", "php": "PHP", "react": "React",
    "angular": "Angular", "django": "Django", "flask": "Flask", "fastapi": "FastAPI",
    "spring boot": "Spring Boot", "maven": "Maven", "gradle": "Gradle", "scala": "Scala",
    "kotlin": "Kotlin", "c++": "C++", "rabbitmq": "RabbitMQ", "puppet": "Puppet",
    "chef": "Chef", "saltstack": "SaltStack", "teamcity": "TeamCity",
    "openstack": "OpenStack", "cassandra": "Cassandra", "hadoop": "Hadoop",
    "active directory": "Active Directory", "windows server": "Windows Server",
    "macos": "macOS", "hyper v": "Hyper-V", "vsphere": "vSphere", "eks": "EKS",
    "aks": "AKS", "gke": "GKE", "ec2": "EC2", "s3": "S3", "iam": "IAM", "ci cd": "CI/CD",
    "multi cloud": "Multi-cloud", "multi-cloud": "Multi-cloud", "multicloud": "Multi-cloud",
    "gitops": "GitOps",  # F27-05 (Full test 2 D-08, F-03)
    "sre": "SRE", "jira": "Jira", "confluence": "Confluence", "git": "Git", "yaml": "YAML",
    "operators": "Operators",
    # ATS-06 (14 Dec): "dns" in the ATS line; the tools of the Term Map rows.
    "dns": "DNS", "flux": "Flux", "spinnaker": "Spinnaker", "db2": "DB2", "sybase": "Sybase",
    "circleci": "CircleCI", "rancher": "Rancher", "terragrunt": "Terragrunt", "elk": "ELK",
    "loki": "Loki", "kibana": "Kibana", "opentelemetry": "OpenTelemetry",
}
# Names above that are a way of working, not a product.
PRACTICES = frozenset({"ci cd", "multi cloud", "multi-cloud", "multicloud", "gitops", "sre",
                       "iam", "dns", "operators"})


def tool_name(term: str, ref: Any = None) -> str:
    """The name to show for a tool: the spelling above, else your Skills Inventory's own
    spelling of the same term, else the term as it came."""
    key = canon_term(term)
    if key in TOOL_NAMES:
        return TOOL_NAMES[key]
    backing = ref.lookup(term) if ref is not None else None
    if backing is not None and backing.kind == "skill" and backing.name and (
            canon_term(backing.name) in term_keys(term)):
        return backing.name
    return term


def tool_names(terms: Iterable[str], ref: Any = None) -> list[str]:
    """tool_name() of each, each name once ("go" and "golang" are one Go)."""
    return list(dict.fromkeys(tool_name(t, ref) for t in terms))


# A requirement made only of these words names no tool ("build tooling", "artifact
# repositories", "DevOps tooling", "CI/CD pipelines") and never fails the tech check.
GENERAL_WORDS = frozenset("""
    artifact artifacts repository repositories repo repos build builds tooling tool tools
    pipeline pipelines ci cd devops automation automated scripting scripts script
    monitoring observability logging alerting infrastructure iac as code cloud services
    service platform platforms networking network security testing tests deployment
    deployments release releases management configuration version versioning control
    container containers containerization containerisation orchestration technologies
    technology practices principles concepts solutions environments environment modern
    public private hybrid native based operating system systems os and or of the in with for
""".split())


# SCREEN-06 (10 Dec, Motorola Solutions): "Azure Cloud" was a gap although Azure is yours. Words
# after a cloud's name that say nothing more; "Azure networking" or "AWS Lambda" do.
_CLOUD_WORDS = frozenset({"cloud", "clouds", "public", "platform", "platforms", "service",
                          "services", "environment", "environments", "computing"})


def _just_the_cloud(words: list[str]) -> str | None:
    """"azure cloud", "aws cloud services", "google cloud services" -> the cloud alone."""
    text = " ".join(words).replace("google cloud", "gcp").replace("amazon web services", "aws")
    words = text.split()
    clouds = [w for w in words if w in PROVIDERS]
    if len(clouds) == 1 and all(w in _CLOUD_WORDS for w in words if w not in PROVIDERS):
        return clouds[0]
    return None


def _keys_of(term: str) -> list[str]:
    key = canon_term(term)
    keys = [key] if key else []
    words = [w for w in key.split() if w not in FILLER_WORDS]
    if words and len(words) < len(key.split()):
        keys.append(" ".join(words))
    keys.extend(SYNONYMS[k] for k in list(keys) if k in SYNONYMS)
    cloud = _just_the_cloud(words)
    if cloud and cloud not in keys:
        keys.append(cloud)
    return keys


def kind_word(term: str) -> str:
    """"container orchestration" -> "Container orchestration", "ci cd pipelines" -> "CI/CD
    pipelines", "iac" -> "IaC": the canonical key as a resume writes it."""
    text = re.sub(r"\bci cd\b", "CI/CD", term.strip())
    text = re.sub(r"\biac\b", "IaC", text)
    return text[:1].upper() + text[1:]


def term_keys(term: str | None) -> list[str]:
    """The canonical keys a requirement term is looked up by: as written, then without
    filler words, then its synonym; "Unix/Linux" also by each part ("unix", "linux")."""
    keys = _keys_of(term or "")
    parts = [p for p in re.split(r"\s*/\s*", term or "") if p.strip()]
    if len(parts) > 1:
        for part in parts:
            keys.extend(_keys_of(part))
    return list(dict.fromkeys(keys))


def is_general(term: str | None) -> bool:
    """True when the term is only general words, no tool name."""
    words = canon_term(term).split()
    return bool(words) and all(w in GENERAL_WORDS for w in words)


def split_terms(value: str | None) -> list[str]:
    """A Term Map "JD term" cell may hold several terms: "Go, Golang"."""
    return [part.strip() for part in re.split(r"[,;]", value or "") if part.strip()]


LEVEL_RANK = {"Production": 3, "Hands-on": 2, "Learning": 1}
PROVIDERS = ("aws", "gcp", "azure")


def skill_aliases(name: str) -> list[str]:
    """Other names a Skills Inventory entry answers to, besides its full name:
    "Kubernetes (AKS)" -> Kubernetes, AKS, Kubernetes AKS;
    "GCP Compute Engine / Cloud Storage" -> GCP Compute Engine, Compute Engine, Cloud Storage;
    "AWS EC2" -> EC2. A provider is only dropped when what is left is still specific (two
    words, or a code like EC2 or S3), so "GCP Monitoring" never becomes "Monitoring"."""
    out: list[str] = []
    for part in (p.strip() for p in re.split(r"\s*/\s*", name) if p.strip()):
        match = re.fullmatch(r"(.*?)\s*\((.*)\)", part)
        if not match:
            out.append(part)
            continue
        base, inner = match.group(1).strip(), match.group(2)
        out.append(base)
        for item in (i.strip() for i in re.split(r"[,;]", inner) if i.strip()):
            out.append(item)
            if not item.casefold().startswith(base.casefold()):
                out.append(f"{base} {item}")
    for alias in list(out):
        first, _, rest = alias.partition(" ")
        if first.casefold() in PROVIDERS and rest and (
                " " in rest or rest.isupper() or any(ch.isdigit() for ch in rest)):
            out.append(rest)
    return [a for a in dict.fromkeys(out) if a != name]


def company_key(name: str | None) -> str:
    # "HubSpot (IE)" and "HubSpot" are the same company for matching.
    return canon_company(re.sub(r"\([^)]*\)", " ", name or ""))


@dataclass(frozen=True)
class Skill:
    row_id: str
    name: str
    level: str | None
    category: str | None = None
    where_used: tuple[str, ...] = ()
    notes: str = ""


USE_JOB_WORDS = "Use the job's word"  # the Term Map checkbox (ATS-02)


SIMILAR_TICK = "Similar tool: familiar"  # the Term Map checkbox (RESUME-14)
SIMILAR = "similar"  # Backing.kind: a tool beside a skill of yours


@dataclass(frozen=True)
class TermRow:
    row_id: str
    jd_terms: tuple[str, ...]
    truthful_equivalent: str
    status: str | None
    category: str | None = None
    notes: str = ""
    evidence: tuple[str, ...] = ()  # Evidence Library page IDs ("Backed by evidence")
    # ATS-02 (9 Dec, your choice a): you ticked "Use the job's word": the job's own words for
    # this row ("high availability, disaster recovery") are yours in the ATS check and the
    # resume. Unticked rows (a tool you lack, like Go or Flux) stay out.
    use_job_words: bool = False
    similar: bool = False  # RESUME-14: your tick "Similar tool: familiar"

    @property
    def is_gap(self) -> bool:
        return self.truthful_equivalent.strip().lower() == NONE_EQUIVALENT

    @property
    def backs(self) -> bool:
        return self.status == "Active" and not self.is_gap


@dataclass(frozen=True)
class Company:
    row_id: str
    name: str
    region: str | None = None
    tier: str | None = None
    ind_sponsor: str | None = None
    active: bool = True
    careers_url: str | None = None
    hub_city: str | None = None
    domain: str | None = None  # email domain, filled by hand in Target Companies
    notes: str = ""  # "Added by /newcompanies ...": a row the bot added (company_details)
    ats_platform: str | None = None

    @property
    def tier_number(self) -> int | None:
        match = re.match(r"\s*Tier\s+(\d+)", self.tier or "")
        return int(match.group(1)) if match else None


CERTIFICATE = re.compile(r"\b[A-Z]{2,3}-\d{2,3}\b|certif", re.I)


def similar_groups(s: Settings) -> list[tuple[tuple[str, ...], tuple[str, ...]]]:
    """config resume.similar_tools as (skills, tools) pairs; a broken entry is left out."""
    out = []
    for item in s.resume.get("similar_tools") or []:
        if isinstance(item, dict):
            out.append((tuple(str(x) for x in item.get("skills") or []),
                        tuple(str(x) for x in item.get("tools") or [])))
    return out


@dataclass(frozen=True)
class Backing:
    kind: str  # "skill", "term_map" or "similar" (RESUME-14)
    level: str | None  # "Production" or "Hands-on" for skills, None for Term Map rows
    row_id: str
    name: str


@dataclass
class Reference:
    skills: list[Skill] = field(default_factory=list)
    term_map: list[TermRow] = field(default_factory=list)
    companies: list[Company] = field(default_factory=list)
    # RESUME-14: (skills, the tools similar to them), config resume.similar_tools
    similar: list[tuple[tuple[str, ...], tuple[str, ...]]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._skills = {canon_term(s.name): s for s in self.skills}
        # Parts of combined names ("Kubernetes (AKS)" also backs "Kubernetes"); a full name
        # always wins, and between aliases the higher level wins.
        aliases: dict[str, Skill] = {}
        for skill in self.skills:
            for alias in skill_aliases(skill.name):
                key = canon_term(alias)
                known = aliases.get(key)
                if key and (known is None or LEVEL_RANK.get(skill.level or "", 0)
                            > LEVEL_RANK.get(known.level or "", 0)):
                    aliases[key] = skill
        for key, skill in aliases.items():
            self._skills.setdefault(key, skill)
        self._terms: dict[str, TermRow] = {}
        for row in self.term_map:
            for term in (*row.jd_terms, row.truthful_equivalent):
                key = canon_term(term)
                # An Active backing row wins over a gap or review row for the same term.
                if key and (key not in self._terms or row.backs):
                    self._terms[key] = row
        self._companies = {company_key(c.name): c for c in self.companies}
        self._similar = self._similar_tools()

    def _similar_tools(self) -> dict[str, tuple[str, Skill]]:
        """RESUME-14 (your rule of 29 Dec): {canonical tool: (its name, your skill beside it)}.
        Never a tool you have yourself, a programming language or a certificate."""
        from jobengine.screen.tiering import LANGUAGES

        ticked = [((row.truthful_equivalent,), row.jd_terms) for row in self.term_map
                  if row.similar]
        out: dict[str, tuple[str, Skill]] = {}
        for skills, tools in ticked or self.similar:
            mine = next((s for s in (self._skills.get(k) for name in skills
                                     for k in term_keys(name))
                         if s is not None and s.level in OWNED_LEVELS), None)
            for tool in tools if mine is not None else ():
                key = canon_term(tool)
                known = self._skills.get(key)
                if key and key not in LANGUAGES and not CERTIFICATE.search(tool) and not (
                        known is not None and known.level in OWNED_LEVELS):
                    out.setdefault(key, (tool.strip(), mine))
        return out

    def similar_tool(self, term: str) -> tuple[str, Skill] | None:
        """(the tool's name, your skill beside it), None when `term` is no similar tool."""
        for key in term_keys(term):
            skill = self._skills.get(key)
            if skill is not None and skill.level in OWNED_LEVELS:
                return None
            if key in self._similar:
                return self._similar[key]
        return None

    def similar_names(self) -> list[str]:
        return [name for name, _skill in self._similar.values()]

    def similar_in(self, text: str, title: str = "") -> list[str]:
        """The similar tools a job names, the most important first: in the title, then named
        most often, then named first."""
        from jobengine.apply.cover import _named

        flat = canon(text)
        found = []
        for name, _skill in self._similar.values():
            if not _named(name, text) and not _named(name, title):
                continue
            word = canon(name)
            at = f" {flat} ".find(f" {word} ")
            found.append((not _named(name, title), -f" {flat} ".count(f" {word} "),
                          at if at >= 0 else len(flat), name))
        return [name for *_rank, name in sorted(found)]

    # ------------------------------------------------------------ builders

    @classmethod
    def load(cls, client: NotionClient, s: Settings) -> Reference:
        from jobengine.notion_repo import page_values

        def rows(name: str, props: tuple[str, ...]):
            for page in client.query(s.notion_read[name], properties=props):
                yield page["id"], page_values(page)

        skills = [
            Skill(row_id=pid, name=v.get("Skill") or "", level=v.get("Level"),
                  category=v.get("Category"), where_used=tuple(v.get("Where used") or ()),
                  notes=v.get("Notes") or "")
            for pid, v in rows("skills_inventory",
                               ("Skill", "Level", "Category", "Where used", "Notes"))
            if v.get("Skill")
        ]
        term_map = [
            TermRow(row_id=pid, jd_terms=tuple(split_terms(v.get("JD term"))),
                    truthful_equivalent=v.get("Truthful equivalent") or "",
                    status=v.get("Status"), category=v.get("Category"),
                    notes=v.get("Notes") or "",
                    evidence=tuple(v.get("Backed by evidence") or ()),
                    use_job_words=bool(v.get(USE_JOB_WORDS)),
                    similar=bool(v.get(SIMILAR_TICK)))
            for pid, v in rows("term_map", ("JD term", "Truthful equivalent", "Status",
                                            "Category", "Notes", "Backed by evidence",
                                            USE_JOB_WORDS, SIMILAR_TICK))
            if v.get("JD term")
        ]
        companies = [
            Company(row_id=pid, name=v.get("Company") or "", region=v.get("Region"),
                    tier=v.get("Tier"), ind_sponsor=v.get("IND sponsor"),
                    active=bool(v.get("Active")), careers_url=v.get("Careers URL"),
                    hub_city=v.get("Hub / City"), domain=(v.get("Domain") or "").strip() or None,
                    notes=v.get("Notes") or "", ats_platform=v.get("ATS platform"))
            for pid, v in rows("target_companies", ("Company", "Region", "Tier", "IND sponsor",
                                                    "Active", "Careers URL", "Hub / City",
                                                    "Domain", "Notes", "ATS platform"))
            if v.get("Company")
        ]
        return cls(skills, term_map, companies, similar_groups(s))

    @classmethod
    def fake(cls, base: Path = FIXTURES) -> Reference:
        def load(name: str) -> list[dict]:
            return json.loads((base / name).read_text(encoding="utf-8"))

        skills = [
            Skill(row_id=r["id"], name=r["Skill"], level=r.get("Level"),
                  category=r.get("Category"), where_used=tuple(r.get("Where used") or ()),
                  notes=r.get("Notes") or "")
            for r in load("skills.json")
        ]
        term_map = [
            TermRow(row_id=r["id"], jd_terms=tuple(split_terms(r["JD term"])),
                    truthful_equivalent=r.get("Truthful equivalent") or "",
                    status=r.get("Status"), category=r.get("Category"),
                    notes=r.get("Notes") or "",
                    evidence=tuple(r.get("Backed by evidence") or ()),
                    use_job_words=bool(r.get(USE_JOB_WORDS)))
            for r in load("term_map.json")
        ]
        companies = [
            Company(row_id=r["id"], name=r["Company"], region=r.get("Region"),
                    tier=r.get("Tier"), ind_sponsor=r.get("IND sponsor"),
                    active=r.get("Active", True), careers_url=r.get("Careers URL"),
                    hub_city=r.get("Hub / City"), domain=r.get("Domain"),
                    notes=r.get("Notes") or "", ats_platform=r.get("ATS platform"))
            for r in load("target_companies.json")
        ]
        return cls(skills, term_map, companies)

    # ------------------------------------------------------------ helpers

    def owned_terms(self) -> set[str]:
        """Lowercase terms that count as owned: Production and Hands-on skills, plus JD terms
        and truthful equivalents of Active Term Map rows. "(none)" rows are known gaps."""
        owned = {s.name.lower() for s in self.skills if s.level in OWNED_LEVELS}
        owned.update(key for key, s in self._skills.items() if s.level in OWNED_LEVELS)
        for row in self.term_map:
            if row.backs:
                owned.update(t.lower() for t in row.jd_terms)
                owned.add(row.truthful_equivalent.lower())
        return owned

    def skill_terms(self, levels: tuple[str, ...] = OWNED_LEVELS) -> set[str]:
        """Canonical skill terms (full names and their parts) at the given levels."""
        return {key for key, s in self._skills.items() if s.level in levels}

    def lookup(self, term: str) -> Backing | None:
        for key in term_keys(term):
            skill = self._skills.get(key)
            if skill and skill.level in OWNED_LEVELS:
                return Backing(kind="skill", level=skill.level, row_id=skill.row_id,
                               name=skill.name)
            if key in self._similar:  # RESUME-14: before a Term Map row for the same tool
                beside = self._similar[key][1]
                return Backing(kind=SIMILAR, level=None, row_id=beside.row_id, name=beside.name)
            row = self._terms.get(key)
            if row and row.backs:
                return Backing(kind="term_map", level=None, row_id=row.row_id,
                               name=row.truthful_equivalent)
        return None

    def owns_word(self, term: str) -> bool:
        """ATS-02: the word may go into a resume as written: a Skills Inventory skill you own,
        or a Term Map word you ticked "Use the job's word" for. A Term Map row that only
        backs an equivalent ("Go" -> "scripting and automation") does not count."""
        backing = self.lookup(term)
        if backing is not None and backing.kind == "skill":
            return True
        if self.category_backing(term) is not None:
            return True  # ATS-03: "Container orchestration", a kind your Kubernetes is
        if backing is None or backing.kind == SIMILAR:
            return False  # RESUME-14: only in the row "Familiar with"
        row = next((r for r in self.term_map if r.row_id == backing.row_id), None)
        return bool(row and row.use_job_words)

    def job_word_terms(self, text: str) -> list[str]:
        """ATS-02: the Term Map words you ticked "Use the job's word" for, as the job writes
        them, that the job text names ("High availability", "Disaster recovery")."""
        flat = f" {canon(text)} "
        out: list[str] = []
        for row in self.term_map:
            if not (row.backs and row.use_job_words):
                continue
            for term in row.jd_terms:
                key = canon(term)
                if canon_term(term) in self._similar:
                    continue  # RESUME-14
                if key and f" {key} " in flat and term.strip() not in out:
                    out.append(term.strip())
        return out

    def unticked_words(self, terms: Iterable[str]) -> list[str]:
        """ATS-06 (14 Dec, Just Eat Takeaway): the job's words for your own work ("DNS", "root
        cause analysis") whose Term Map row only waits for your "Use the job's word" tick. A
        row with a product you do not have (Go, Datadog, Chef), or whose Notes say "never
        claim", is not one: a tick would put that name in your resume."""
        out: list[str] = []
        for term in terms:
            backing = self.lookup(term)
            if backing is None or backing.kind != "term_map" or self.owns_word(term):
                continue
            row = next((r for r in self.term_map if r.row_id == backing.row_id), None)
            if row is None or "never claim" in row.notes.casefold():
                continue
            keys = {canon_term(t) for t in row.jd_terms}
            if not any(k in TOOL_NAMES and k not in PRACTICES for k in keys):
                out.append(term)
        return out

    def category_backing(self, term: str) -> Backing | None:
        """Your best owned skill of the kind a general requirement names ("Scripting
        language": Bash), or None."""
        for key in term_keys(term):
            category = CATEGORY_OF.get(key)
            if category is None:
                continue
            owned = [s for s in self.skills if s.category == category
                     and s.level in OWNED_LEVELS]
            if owned:
                best = min(owned, key=lambda s: OWNED_LEVELS.index(s.level or "Hands-on"))
                return Backing(kind="skill", level=best.level, row_id=best.row_id,
                               name=best.name)
        return None

    def kind_words(self, terms: Iterable[str]) -> list[str]:
        """ATS-03 (10 Dec, a resume per country): the job's words for a kind of skill that a
        skill of yours is ("container orchestration": Kubernetes; "configuration management":
        Ansible), as a resume shows them. Screening already counted them as yours; the resume
        never named them and the ATS check called them tools you do not have."""
        out: list[str] = []
        for term in terms:
            if self.category_backing(term) is None:
                continue
            word = kind_word(term)
            if word not in out:
                out.append(word)
        return out

    def is_known_gap(self, term: str) -> bool:
        row = self._terms.get(canon_term(term))
        return bool(row and row.is_gap)

    def skill_level(self, term: str) -> str | None:
        """The Skills Inventory level for a term, whatever it is (Learning included)."""
        skill = self._skills.get(canon_term(term))
        return skill.level if skill else None

    def term_row(self, term: str) -> TermRow | None:
        return self._terms.get(canon_term(term))

    def evidence_for(self, terms: list[str]) -> list[str]:
        """Evidence Library page IDs linked from the Active Term Map rows behind `terms`."""
        out: list[str] = []
        for term in terms:
            row = self.term_row(term)
            if row and row.backs:
                out.extend(e for e in row.evidence if e not in out)
        return out

    def company(self, name: str | None) -> Company | None:
        return self._companies.get(company_key(name)) if name else None
