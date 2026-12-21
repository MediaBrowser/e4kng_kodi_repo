#!/usr/bin/env python3

import hashlib
import re
import shutil
import zipfile
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[2]
REPOSITORY_URL = "https://MediaBrowser.github.io/e4kng_kodi_repo"
REPOSITORIES = {
    "repo": {
        "id": "repository.e4kng_kodi_repo.stable",
        "name": "E4KNG Kodi Stable Addons",
        "description": "This repository contains stable Emby for Kodi Next Gen add-ons.",
        "zip": "repository.e4kng_kodi_repo-stable.zip",
    },
    "repo-beta": {
        "id": "repository.e4kng_kodi_repo.beta",
        "name": "E4KNG Kodi Beta Addons",
        "description": "This repository contains beta Emby for Kodi Next Gen add-ons.",
        "zip": "repository.e4kng_kodi_repo-beta.zip",
    },
}
REQUIRED_RESOURCE_FILES = ("icon.png", "fanart.jpg")


def get_kodi_directories(repository):
    directories = []
    for directory in repository.iterdir():
        match = re.fullmatch(r"v(\d+)", directory.name)
        if directory.is_dir() and not directory.is_symlink() and match:
            directories.append((int(match.group(1)), directory))

    return sorted(directories, key=lambda item: item[0], reverse=True)


def version_key(version):
    """Sort key for Kodi versions: 9 < 10, and 1.0~beta < 1.0 < 1.0+matrix.1."""
    key = []
    for token in re.findall(r"\d+|[A-Za-z]+|~", version):
        if token == "~":
            key.append((0,))
        elif token.isdigit():
            key.append((3, int(token)))
        else:
            key.append((2, token.lower()))
    key.append((1,))
    return key


def read_package(zip_path, expected_id):
    """Read addon.xml from an add-on ZIP. The top folder may have any name."""
    name = zip_path.relative_to(ROOT)
    with zipfile.ZipFile(zip_path) as archive:
        top_folders = {entry.split("/", 1)[0] for entry in archive.namelist()}
        if len(top_folders) != 1:
            raise RuntimeError(f"{name}: ZIP must contain exactly one top-level folder")
        top = top_folders.pop()
        if f"{top}/addon.xml" not in archive.namelist():
            raise RuntimeError(f"{name}: no addon.xml in folder '{top}'")
        content = archive.read(f"{top}/addon.xml")

    root = ElementTree.fromstring(content)
    addon_id = root.attrib.get("id")
    version = root.attrib.get("version", "")
    if root.tag != "addon" or addon_id != expected_id:
        raise RuntimeError(f"{name}: add-on id '{addon_id}' does not match folder '{expected_id}'")
    if not re.fullmatch(r"[A-Za-z0-9.+~_-]+", version):
        raise RuntimeError(f"{name}: invalid version '{version}'")

    return {"path": zip_path, "top": top, "xml": content, "root": root, "version": version}


def sync_addon_from_zip(addon_directory):
    """Extract addon.xml and artwork from the newest ZIP in an add-on folder."""
    addon_id = addon_directory.name
    packages = [read_package(path, addon_id) for path in sorted(addon_directory.glob("*.zip"))]
    if not packages:
        return

    # Kodi downloads <id>/<id>-<version>.zip, so enforce exactly that file name.
    for package in packages:
        source = package["path"]
        target = addon_directory / f"{addon_id}-{package['version']}.zip"
        if source == target:
            continue
        if target.exists():
            if source.read_bytes() != target.read_bytes():
                raise RuntimeError(
                    f"{source.relative_to(ROOT)} has the same version as {target.name} "
                    "but different content. Raise the version or delete one of them."
                )
            source.unlink()
        else:
            source.rename(target)
        package["path"] = target
        print(f"Renamed: {source.name} -> {target.name}")

    newest = max(packages, key=lambda package: version_key(package["version"]))
    (addon_directory / "addon.xml").write_bytes(newest["xml"])

    with zipfile.ZipFile(newest["path"]) as archive:
        for asset in newest["root"].findall("./extension/assets/*"):
            relative = PurePosixPath((asset.text or "").strip())
            if not relative.parts:
                continue
            if relative.is_absolute() or ".." in relative.parts or relative.suffix.lower() not in (
                ".png", ".jpg", ".jpeg", ".gif"
            ):
                print(f"Skipped unsafe asset path: {relative}")
                continue
            member = f"{newest['top']}/{relative.as_posix()}"
            if member not in archive.namelist():
                print(f"Warning: {newest['path'].name} lacks asset {relative}")
                continue
            output = addon_directory / relative
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(archive.read(member))

    print(f"Extracted: {addon_id} {newest['version']}")


def get_addon_xml(addon_directory):
    addon_xml = addon_directory / "addon.xml"
    if not addon_xml.is_file():
        raise RuntimeError(f"Missing addon.xml: {addon_xml.relative_to(ROOT)}")

    content = addon_xml.read_text(encoding="utf-8")
    root = ElementTree.fromstring(content)
    if root.tag != "addon":
        raise RuntimeError(f"Invalid addon.xml root element: {addon_xml.relative_to(ROOT)}")

    addon_id = root.attrib.get("id")
    if not addon_id:
        raise RuntimeError(f"Missing addon id: {addon_xml.relative_to(ROOT)}")
    if addon_id != addon_directory.name:
        raise RuntimeError(
            f"Addon directory '{addon_directory.name}' does not match addon id '{addon_id}'"
        )

    content = re.sub(r"^\s*<\?xml[^?]*\?>", "", content, count=1).strip()
    return addon_id, content


def generate_addons_xml(version_directory):
    addons = []
    addon_directories = sorted(
        (directory for directory in version_directory.iterdir()
         if directory.is_dir() and not directory.is_symlink()),
        key=lambda directory: directory.name.casefold()
    )

    for addon_directory in addon_directories:
        sync_addon_from_zip(addon_directory)
        addon_xml = addon_directory / "addon.xml"
        if not addon_xml.is_file():
            continue
        addon_id, content = get_addon_xml(addon_directory)
        addons.append((addon_id, content))

    if not addons:
        raise RuntimeError(f"No add-ons found in {version_directory.relative_to(ROOT)}")

    output = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        "<addons>",
    ]
    output.extend(content for _, content in addons)
    output.extend(["</addons>", ""])

    addons_xml = version_directory / "addons.xml"
    addons_xml.write_text("\n".join(output), encoding="utf-8")

    checksum = hashlib.md5(addons_xml.read_bytes()).hexdigest()
    (version_directory / "addons.xml.md5").write_text(
        f"{checksum}  addons.xml\n", encoding="ascii"
    )

    print(f"Generated: {addons_xml.relative_to(ROOT)} ({len(addons)} add-ons)")
    print(f"Generated: {(version_directory / 'addons.xml.md5').relative_to(ROOT)}")


def generate_repository_addon_xml(repository_name, configuration, kodi_directories):
    repository_id = configuration["id"]
    repository_display_name = configuration["name"]
    repository_base = f"{REPOSITORY_URL}/{repository_name}"

    lines = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        f'<addon id="{repository_id}" name="{repository_display_name}" version="1.0.0" provider-name="">',
        "    <requires>",
        '        <import addon="xbmc.addon" version="12.0.0"/>',
        "    </requires>",
        f'    <extension point="xbmc.addon.repository" name="{repository_display_name}">',
    ]

    for kodi_version, directory in kodi_directories:
        minversion = f"{kodi_version - 1}.999.0"
        directory_url = f"{repository_base}/{directory.name}/"
        lines.extend([
            f'        <dir minversion="{minversion}">',
            f'            <info compressed="false">{directory_url}addons.xml</info>',
            f'            <checksum>{directory_url}addons.xml.md5</checksum>',
            f'            <datadir zip="true">{directory_url}</datadir>',
            "        </dir>",
        ])

    lines.extend([
        "    </extension>",
        '    <extension point="xbmc.addon.metadata">',
        f"        <summary>{repository_display_name} Repository</summary>",
        f"        <description>{configuration['description']}</description>",
        "        <disclaimer></disclaimer>",
        "        <platform>all</platform>",
        "        <assets>",
        "            <icon>resources/icon.png</icon>",
        "            <fanart>resources/fanart.jpg</fanart>",
        "        </assets>",
        "    </extension>",
        "</addon>",
        "",
    ])

    return "\n".join(lines)


def write_repository_zip(repository_name, configuration, addon_xml):
    repository_id = configuration["id"]
    zip_path = ROOT / configuration["zip"]
    resources_directory = ROOT / "resources"

    # Keep icon and fanart from the existing ZIP; files in resources/ take precedence.
    resources = {}
    prefix = f"{repository_id}/resources/"
    if zip_path.is_file():
        with zipfile.ZipFile(zip_path) as archive:
            for name in archive.namelist():
                if name.startswith(prefix) and not name.endswith("/"):
                    resources[name[len(prefix):]] = archive.read(name)
    if resources_directory.is_dir():
        for path in resources_directory.rglob("*"):
            if path.is_file() and not path.is_symlink():
                resources[path.relative_to(resources_directory).as_posix()] = path.read_bytes()

    for resource_name in REQUIRED_RESOURCE_FILES:
        if resource_name not in resources:
            print(f"Not included in {zip_path.name}: resources/{resource_name} not found")

    files = [(f"{repository_id}/addon.xml", addon_xml.encode("utf-8"))]
    files.extend((prefix + name, resources[name]) for name in sorted(resources, key=str.casefold))

    with zipfile.ZipFile(zip_path, "w") as archive:
        for name, data in files:
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)

    print(f"Generated: {zip_path.relative_to(ROOT)}")


def main():
    for repository_name, configuration in REPOSITORIES.items():
        repository = ROOT / repository_name
        if not repository.is_dir():
            raise RuntimeError(f"Repository directory not found: {repository_name}")

        kodi_directories = get_kodi_directories(repository)
        if not kodi_directories:
            raise RuntimeError(f"No Kodi version directories found in {repository_name}")

        for _, version_directory in kodi_directories:
            generate_addons_xml(version_directory)

        addon_xml = generate_repository_addon_xml(
            repository_name, configuration, kodi_directories
        )
        ElementTree.fromstring(addon_xml)
        write_repository_zip(repository_name, configuration, addon_xml)


if __name__ == "__main__":
    main()
