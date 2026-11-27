"""
Probe a ZIM file with python-libzim and report versions + API capabilities.
Run: python probe_libzim.py some.zim
"""
import sys
import platform
import importlib.metadata as md

def report_versions():
    print("=" * 60)
    print("ENVIRONMENT")
    print("=" * 60)
    print(f"Python:        {sys.version.split()[0]}")
    print(f"Platform:      {platform.platform()}")
    print(f"Machine:       {platform.machine()}")

    for pkg in ("libzim", "python-libzim"):
        try:
            print(f"{pkg:14} {md.version(pkg)}")
        except md.PackageNotFoundError:
            pass

    # libzim exposes the underlying C++ version at runtime
    try:
        import libzim
        for attr in ("__version__", "version", "LIBZIM_VERSION"):
            if hasattr(libzim, attr):
                print(f"libzim.{attr:16} {getattr(libzim, attr)}")
    except Exception as e:
        print(f"(could not introspect libzim: {e})")
    print()

def probe(zim_path):
    from libzim.reader import Archive
    from libzim import __version__ as libzim_version  # may not exist

    print("=" * 60)
    print(f"PROBING: {zim_path}")
    print("=" * 60)

    arch = Archive(zim_path)

    # --- ZIM-level metadata ---
    try:
        keys = list(arch.metadata_keys)
        print(f"metadata_keys ({len(keys)}): {keys}")
        for key in ("Name", "Title", "Language", "Creator", "Date", "Publisher"):
            if key in keys:
                print(f"  {key:10} = {arch.get_metadata(key)!r}")
    except Exception as e:
        print(f"metadata_keys failed: {e}")

    # --- Entry count ---
    print(f"entry_count: {arch.entry_count}")
    print()

    # --- API capability check ---
    print("API CAPABILITIES:")
    has_by_id = hasattr(arch, "get_entry_by_id")
    has_by_path = hasattr(arch, "get_entry_by_path")
    print(f"  get_entry_by_id:    {has_by_id}")
    print(f"  get_entry_by_path:  {has_by_path}")
    if not has_by_id and not has_by_path:
        print("  !! No public entry accessor found — investigate version")
        return

    # --- Sample first N entries ---
    print()
    print("SAMPLE (first 10 non-redirect entries):")
    print(f"  {'idx':>6}  {'mime':30}  {'size':>10}  path")
    shown = 0
    mime_counts = {}
    for i in range(min(arch.entry_count, 10_000)):
        entry = arch.get_entry_by_id(i)
        if entry.is_redirect:
            continue
        item = entry.get_item()
        mime = item.mimetype
        size = item.size
        mime_counts[mime] = mime_counts.get(mime, 0) + 1
        if shown < 10:
            print(f"  {i:>6}  {mime:30}  {size:>10}  {entry.path[:60]}")
            shown += 1

    # --- MIME histogram (sample window) ---
    print()
    print("MIME HISTOGRAM (first 10k entries):")
    for mime, n in sorted(mime_counts.items(), key=lambda kv: -kv[1]):
        print(f"  {n:>6}  {mime}")

    # --- Size sanity: check whether .size needs decompression ---
    print()
    print("SIZE SANITY CHECK (first non-redirect entry):")
    for i in range(arch.entry_count):
        entry = arch.get_entry_by_id(i)
        if entry.is_redirect:
            continue
        item = entry.get_item()
        print(f"  path:   {entry.path}")
        print(f"  mime:   {item.mimetype}")
        print(f"  size:   {item.size}")
        if item.size in (0, None):
            print("  !! WARNING: size is 0/None — .size may not be populated")
            print("     without decompression in this libzim version.")
        else:
            print("  OK: size populated without touching .content")
        break

if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(f"usage: {sys.argv[0]} <file.zim>")
        sys.exit(1)
    report_versions()
    probe(sys.argv[1])
