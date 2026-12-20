"""A separate library of small synthetic projects for exploring Studio."""

from .archives import ArchiveService
from .projects import ProjectStore


def create_demo(folder):
    folder.mkdir(parents=True, exist_ok=False)
    store = ProjectStore(folder / "Local records")
    service = ArchiveService(store)
    bay, field, shelf = [
        folder / name for name in ("Archive bay", "Field kit", "Edit suite")
    ]
    for root in (bay, field, shelf, folder / "Retrieval"):
        root.mkdir()

    def project(title, files):
        root = folder / "Projects" / title
        root.mkdir(parents=True)
        for index, name in enumerate(files, 1):
            leaf = root / name
            leaf.parent.mkdir(parents=True, exist_ok=True)
            leaf.write_bytes(
                (b"sample media - " + str(index).encode()) * (index * 4096)
            )
        (root / "Credits.txt").write_bytes(b"Shared credit sheet")
        return root, store.register(root, title)["id"]

    def scan(key, label):
        latest = store.scan(key)
        store.milestone(key, latest["id"], label, "Synthetic sample")
        return latest["id"]

    def copy(key, drive, **options):
        plan = service.plan(key, drive, **options)
        return service.run(plan["id"], approve=True)

    coast, key = project(
        "Atlantic light",
        [
            "Delivery/Trailer.mov",
            "Reels/Harbour.mov",
            "Reels/Swell.mov",
            "Audio/Surf.wav",
            "Poster.jpg",
            "Storyboard.pdf",
        ],
    )
    rough = scan(key, "First cut")
    baseline = copy(key, bay)
    (coast / "Delivery/Trailer.mov").write_bytes(b"second cut" * 65536)
    (coast / "Poster.jpg").unlink()
    scan(key, "Festival delivery")
    delta = copy(key, field, since=rough)
    _, ceramics = project(
        "Ceramics catalogue",
        [
            "Photos/Glaze.jpg",
            "Photos/Clay.jpg",
            "Photos/Porcelain.jpg",
            "Catalogue.pdf",
            "Cache/Thumbnails.tmp",
        ],
    )
    scan(ceramics, "Autumn collection")
    copy(ceramics, bay, exclude=["Cache/*"])
    _, wild = project(
        "Forest field notes",
        [
            "Session.wav",
            "Interviews.mov",
            "Photos/Canopy.jpg",
            "Guide.pdf",
            "Music.wav",
        ],
    )
    scan(wild, "Final mix")
    copy(wild, shelf)
    copy(wild, field)
    _, prints = project(
        "Letterpress annual",
        ["Covers/Ink.jpg", "Covers/Type.jpg", "Layout.pdf", "Invoice.pdf"],
    )
    scan(prints, "Design review")
    _, sound = project("Night radio", ["Audio/Night.wav", "Audio/Outro.wav", "Mix.wav"])
    scan(sound, "On air")
    copy(sound, field)
    project("Winter research", ["Brief.txt"])
    return store, baseline, delta, key
