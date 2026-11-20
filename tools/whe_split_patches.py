"""Split WHE's shared patch-A.MPQ folder into the patches the launcher ships.

  python -I tools/whe_split_patches.py SOURCE DATA [--mpq-build PATH]

SOURCE is a patch-A.MPQ folder (WHE-common's, or a client's); DATA is the client's Data folder, which receives:
  patch-WHE.MPQ             folder: Interface without Interface/Cinematics (small, changes often, updated per file)
  patch-WHE-assets.MPQ      Cameras, Character, Creature, custom, ITEM, Spells, Textures, World
  patch-WHE-sounds.MPQ      Sound
  patch-WHE-cinematics.MPQ  Interface/Cinematics
The MPQs are packed with WHE-256-bit's tools/models/mpq_build.py (LZMA) and verified. Any other top-level folder
stops the split, so nothing is left out silently. An existing patch-WHE.MPQ folder is replaced."""
import argparse, os, shutil, subprocess, sys, tempfile

ASSETS = {"cameras", "character", "creature", "custom", "item", "spells", "textures", "world"}
KNOWN = ASSETS | {"interface", "sound"}


def pack(mpq_build, folder, output, exclude):
    for step in ([], ["--verify"]):
        subprocess.run([sys.executable, "-I", mpq_build, *step, folder, output, "--exclude", *exclude], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source")
    parser.add_argument("data")
    parser.add_argument("--mpq-build", default=r"D:\GitHub\WHE-256-bit\tools\models\mpq_build.py")
    args = parser.parse_args()

    tops = os.listdir(args.source)
    unknown = [t for t in tops if t.lower() not in KNOWN]
    if unknown:
        sys.exit(f"{args.source}: no patch for {', '.join(unknown)}")
    interface = next((t for t in tops if t.lower() == "interface"), None)

    # patch-WHE.MPQ: Interface without the cinematics
    whe = os.path.join(args.data, "patch-WHE.MPQ")
    if os.path.exists(whe):
        shutil.rmtree(whe)
    cinematics = None
    if interface:
        shutil.copytree(os.path.join(args.source, interface), os.path.join(whe, interface),
                        ignore=lambda folder, names: [n for n in names if n.lower() == "cinematics"
                                                      and os.path.samefile(folder, os.path.join(args.source, interface))])
        cinematics = next((n for n in os.listdir(os.path.join(args.source, interface)) if n.lower() == "cinematics"), None)

    pack(args.mpq_build, args.source, os.path.join(args.data, "patch-WHE-assets.MPQ"),
         [t for t in tops if t.lower() not in ASSETS])
    pack(args.mpq_build, args.source, os.path.join(args.data, "patch-WHE-sounds.MPQ"),
         [t for t in tops if t.lower() != "sound"])
    if cinematics:
        with tempfile.TemporaryDirectory(dir=args.data) as stage:
            shutil.copytree(os.path.join(args.source, interface, cinematics), os.path.join(stage, interface, cinematics))
            pack(args.mpq_build, stage, os.path.join(args.data, "patch-WHE-cinematics.MPQ"), [])
    print("done")


if __name__ == "__main__":
    main()
