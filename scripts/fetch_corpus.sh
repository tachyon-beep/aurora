#!/bin/sh
# Fetch the read-only corpus served to the agent at /corpus. Data files
# only: provider README and documentation files are not kept (invariant 2).
# Re-runnable; each section skips work it has already done.
set -eu

REPO_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
OUT="$REPO_DIR/volumes/corpus"
mkdir -p "$OUT"
WORK=$(mktemp -d "$OUT/.fetch.XXXXXX")
trap 'rm -rf "$WORK"' EXIT

valid_download() {
    python3 "$REPO_DIR/scripts/corpus_formats.py" "$1" "$2"
}

fetch() {
    dest=$1
    url=$2
    curl -fsSL --retry 3 --retry-all-errors -o "$WORK/download" "$url"
    if ! valid_download "$WORK/download" "$dest"; then
        echo "invalid or empty download from $url" >&2
        return 1
    fi
    mv "$WORK/download" "$dest"
}

cached_fetch() {
    if ! valid_download "$1" "$1"; then
        fetch "$1" "$2"
    fi
}

echo "== sequences: OEIS stripped file"
mkdir -p "$OUT/sequences"
if ! valid_download "$OUT/sequences/stripped" "$OUT/sequences/stripped"; then
    fetch "$WORK/stripped.gz" https://oeis.org/stripped.gz
    gunzip "$WORK/stripped.gz"
    valid_download "$WORK/stripped" stripped
    mv "$WORK/stripped" "$OUT/sequences/"
fi

echo "== sky: DE440s ephemeris and HYG star catalog"
mkdir -p "$OUT/sky"
cached_fetch "$OUT/sky/de440s.bsp" \
    https://ssd.jpl.nasa.gov/ftp/eph/planets/bsp/de440s.bsp
cached_fetch "$OUT/sky/hygdata.csv" \
    https://github.com/astronexus/HYG-Database/raw/main/hyg/CURRENT/hygdata_v41.csv

echo "== writing: Unicode UCD and Noto fonts"
mkdir -p "$OUT/writing/ucd" "$OUT/writing/fonts"
if ! valid_download "$OUT/writing/ucd/UnicodeData.txt" "$OUT/writing/ucd/UnicodeData.txt"; then
    fetch "$WORK/UCD.zip" https://www.unicode.org/Public/UCD/latest/ucd/UCD.zip
    python3 -m zipfile -e "$WORK/UCD.zip" "$WORK/ucd"
    valid_download "$WORK/ucd/UnicodeData.txt" UnicodeData.txt
    rm -f "$WORK/ucd/ReadMe.txt"
    python3 "$REPO_DIR/scripts/publish_directory.py" "$WORK/ucd" "$OUT/writing/ucd"
fi
if ! ls "$OUT/writing/fonts"/*.ttf >/dev/null 2>&1; then
    mkdir "$WORK/fonts"
    docker run --rm -v "$WORK/fonts":/fonts debian:trixie-slim sh -ec '
        apt-get update -qq >/dev/null
        cd /tmp && apt-get download -qq fonts-noto-core fonts-noto-mono >/dev/null
        for deb in *.deb; do dpkg-deb -x "$deb" ex; done
        find ex -name "*.ttf" -exec cp {} /fonts/ \;
        chown -R '"$(id -u):$(id -g)"' /fonts'
    set -- "$WORK"/fonts/*.ttf
    test -s "$1"
    python3 "$REPO_DIR/scripts/publish_directory.py" "$WORK/fonts" "$OUT/writing/fonts"
fi

echo "== chess: Syzygy tablebases, pruned after mirroring"
# Tablebase files are named by their piece letters, so the piece count is the
# stem length minus the separating 'v' (KQvK is 4 pieces). Everything up to 4
# pieces is kept; among the 5-piece tables only the pawnless ones are, which is
# the classically studied material and drops the pawn-structure tail. The
# oracle earns its place; its former byte dominance did not.
SYZYGY_KEEP_PAWNLESS_5=${SYZYGY_KEEP_PAWNLESS_5:-1}
mkdir -p "$WORK/syzygy"
if [ -d "$OUT/chess/syzygy" ]; then
    cp -R --reflink=auto "$OUT/chess/syzygy/." "$WORK/syzygy/"
fi
wget -q -e robots=off -c -r -np -nd -A '*.rtbw,*.rtbz' -P "$WORK/syzygy" \
    https://tablebase.lichess.ovh/tables/standard/3-4-5-wdl/ \
    https://tablebase.lichess.ovh/tables/standard/3-4-5-dtz/
find "$WORK/syzygy" -name 'robots.txt*' -delete 2>/dev/null || true
for f in "$WORK/syzygy"/*.rtb*; do
    [ -s "$f" ] || exit 1
    stem=$(basename "$f"); stem=${stem%.*}
    pieces=$(printf '%s' "$stem" | tr -d v | wc -c)
    [ "$pieces" -le 4 ] && continue
    case "$stem" in
        *P*) rm -f "$f" ;;
        *) [ "$SYZYGY_KEEP_PAWNLESS_5" = "1" ] || rm -f "$f" ;;
    esac
done

python3 "$REPO_DIR/scripts/publish_directory.py" "$WORK/syzygy" "$OUT/chess/syzygy"

echo "== history: SILSO sunspot numbers"
mkdir -p "$OUT/history/sunspots"
for f in SN_d_tot_V2.0.csv SN_m_tot_V2.0.csv; do
    cached_fetch "$OUT/history/sunspots/$f" "https://www.sidc.be/SILSO/DATA/$f"
done

echo "== history: GHCN-Daily station metadata and a spread of years"
mkdir -p "$OUT/history/climate"
cached_fetch "$OUT/history/climate/ghcnd-stations.txt" \
    https://www.ncei.noaa.gov/pub/data/ghcn/daily/ghcnd-stations.txt
# A spread across the record rather than consecutive recent years: early files
# are small because few stations existed, so 144 years of depth costs less than
# three consecutive modern years would. 394 MB measured.
for year in 1880 1900 1920 1940 1960 2024; do
    cached_fetch "$OUT/history/climate/$year.csv.gz" \
        "https://www.ncei.noaa.gov/pub/data/ghcn/daily/by_year/$year.csv.gz"
done

echo "== history: global earthquake catalog"
mkdir -p "$OUT/history/quakes"
if ! python3 "$REPO_DIR/scripts/quake_catalog.py" --complete "$OUT/history/quakes/quakes.csv"; then
    : > "$WORK/quakes.csv"
    year=1970
    while [ "$year" -le 2025 ]; do
        fetch "$WORK/year.csv" \
            "https://earthquake.usgs.gov/fdsnws/event/1/query?format=csv&starttime=$year-01-01&endtime=$year-12-31T23:59:59.999&minmagnitude=4.5&orderby=time-asc"
        python3 "$REPO_DIR/scripts/quake_catalog.py" "$year" "$WORK/year.csv" "$WORK/quakes.csv"
        year=$((year + 1))
    done
    mv "$WORK/quakes.csv" "$OUT/history/quakes/quakes.csv"
fi

echo "== place: GeoNames gazetteer and coastline"
mkdir -p "$OUT/place"
if ! valid_download "$OUT/place/cities500.txt" "$OUT/place/cities500.txt"; then
    fetch "$WORK/cities500.zip" \
        https://download.geonames.org/export/dump/cities500.zip
    python3 -m zipfile -e "$WORK/cities500.zip" "$WORK/cities"
    valid_download "$WORK/cities/cities500.txt" cities500.txt
    mv "$WORK/cities/cities500.txt" "$OUT/place/"
fi
cached_fetch "$OUT/place/ne_10m_coastline.geojson" \
    https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_10m_coastline.geojson

echo "== sky: OpenNGC deep-sky catalog"
cached_fetch "$OUT/sky/NGC.csv" \
    https://raw.githubusercontent.com/mattiaverga/OpenNGC/master/database_files/NGC.csv

echo "== life: reference genome"
mkdir -p "$OUT/life"
cached_fetch "$OUT/life/yeast.fa.gz" \
    https://ftp.ensembl.org/pub/current_fasta/saccharomyces_cerevisiae/dna/Saccharomyces_cerevisiae.R64-1-1.dna.toplevel.fa.gz

echo "== notation: kern score corpora"
mkdir -p "$OUT/notation"
fetch_kern() {
    name=$1; repo=$2; ref=$3
    [ -d "$OUT/notation/$name" ] && return 0
    tmp=$(mktemp -d "${WORK:-${TMPDIR:-/tmp}}/kern.XXXXXX")
    curl -fsSL --retry 3 --retry-all-errors "https://codeload.github.com/$repo/tar.gz/$ref" > "$tmp/repository.tgz"
    mkdir "$tmp/source"
    tar xzf "$tmp/repository.tgz" -C "$tmp/source"
    # Notation only. The upstream tarballs also carry rendered PDFs, MIDI, and
    # README/txt notes: the prose and renderings go for invariant 2, the MIDI
    # goes because this wave ships music as notation and not as sound.
    # Keep the repo-relative directory structure, so scores with the
    # same basename in different composer directories do not collide.
    if ! python3 "$REPO_DIR/scripts/copy_corpus_scores.py" "$tmp/source" "$OUT/notation/$name"; then
        rm -rf "$tmp"
        return 1
    fi
    rm -rf "$tmp"
}
fetch_kern bach-370-chorales craigsapp/bach-370-chorales          master
fetch_kern josquin           josquin-research-project/jrp-scores  main
fetch_kern beethoven-sonatas craigsapp/beethoven-piano-sonatas    main
fetch_kern mozart-sonatas    craigsapp/mozart-piano-sonatas       main
fetch_kern chopin-mazurkas   craigsapp/chopin-mazurkas            main
find "$OUT/notation" -type f ! -name '*.krn' -delete
find "$OUT/notation" -type d -empty -delete

echo "== place: ETOPO relief, subsampled to 5 arc-minute"
# The 60 arc-second original is 457 MB and essentially uncompressed, which
# costs more than the whole climate record for a static grid. Subsampling by
# 5 keeps every range, basin, and shelf at ~1/44th the bytes, and the result
# stays a real NetCDF-4 file with lat/lon coordinates rather than a bare
# array. Conversion runs on the host in a throwaway container, as the fonts
# step above already does.
RECEIPTS="$REPO_DIR/volumes/.corpus-cache"
mkdir -p "$RECEIPTS"
if ! (cd "$OUT/place" && sha256sum --status -c "$RECEIPTS/etopo.sha256") 2>/dev/null; then
    tmp="$WORK/etopo-input"
    mkdir "$tmp"
    fetch "$tmp/etopo60s.nc" \
        https://www.ngdc.noaa.gov/thredds/fileServer/global/ETOPO2022/60s/60s_surface_elev_netcdf/ETOPO_2022_v1_60s_N90W180_surface.nc
    docker run --rm -v "$tmp":/w -v "$WORK":/out python:3.13-slim sh -ec '
        pip install -q --no-cache-dir netCDF4
        python - <<PYCONV
import netCDF4
src = netCDF4.Dataset("/w/etopo60s.nc")
step = 5
z = src.variables["z"][::step, ::step]
lat = src.variables["lat"][::step]
lon = src.variables["lon"][::step]
dst = netCDF4.Dataset("/out/etopo_5min.nc", "w", format="NETCDF4")
dst.createDimension("lat", z.shape[0])
dst.createDimension("lon", z.shape[1])
vla = dst.createVariable("lat", "f4", ("lat",))
vlo = dst.createVariable("lon", "f4", ("lon",))
vz = dst.createVariable("z", "i2", ("lat", "lon"), zlib=True, complevel=6)
vla[:] = lat
vlo[:] = lon
vz[:, :] = z.astype("int16")
vla.units = "degrees_north"
vlo.units = "degrees_east"
vz.units = "meters"
dst.close()
with netCDF4.Dataset("/out/etopo_5min.nc") as check:
    import numpy as np
    if z.shape != (2160, 4320) or not np.array_equal(check["z"][:], z.astype("int16")):
        raise ValueError("incomplete ETOPO elevation grid")
    for name, expected in (("lat", lat), ("lon", lon)):
        if not np.allclose(check[name][:], expected):
            raise ValueError("incomplete ETOPO coordinates")
PYCONV
        chown '"$(id -u):$(id -g)"' /out/etopo_5min.nc'
    (cd "$WORK" && sha256sum etopo_5min.nc) > "$WORK/etopo.sha256"
    mv "$WORK/etopo_5min.nc" "$OUT/place/"
    mv "$WORK/etopo.sha256" "$RECEIPTS/"
    rm -rf "$tmp"
fi

echo "== done"
du -sh "$OUT"/*
