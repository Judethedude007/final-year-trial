# MIDPD: Multi-Interface Distributed Parallel Download Acceleration

Downloads one file over several network interfaces at once using HTTP range requests.

## Start (GitHub Codespaces or any Linux)

In Codespaces the setup runs by itself (rebuild the container after adding these files).
On your own Ubuntu machine:

    sudo apt install python3-venv iproute2 aria2 mptcpize
    python3 -m venv .venv && source .venv/bin/activate
    pip install -e '.[test]'

Then:

    pytest                                  # automated tests
    midpd get <url>                         # download over the normal route
    midpd serve                             # dashboard at http://127.0.0.1:8000

## Try three links without any extra hardware

    sudo "$(which python)" testbed/benchmark.py --size 24 --runs 5
    sudo "$(which python)" testbed/benchmark.py --size 24 --runs 5 --shaper tc --out results-tc.csv

This builds a virtual network (`testbed/netns.sh`), runs scenarios S1 to S7 and writes a CSV.
The first run shapes the links inside the test server and works anywhere. The second shapes
them in the Linux kernel and adds the Multipath TCP baseline. A full run takes many minutes;
use `--scenarios S2 --methods single,midpd` for a quick one.

It needs root and network namespaces. If your codespace refuses, use an Ubuntu machine or VM.

## Real hardware

A codespace has only one network card, so real Wi-Fi + hotspot downloads need a Linux laptop.

    midpd interfaces
    sudo testbed/routing.sh up wlan0 usb0
    midpd get <url> -i wlan0,usb0 --sha256 <published checksum>
    sudo testbed/routing.sh down wlan0 usb0

## Flutter dashboard

    cd dashboard
    flutter create . --platforms=linux,web
    flutter pub get
    midpd serve            # in another terminal
    flutter run -d linux

The Flutter code has not been compiled yet. `midpd serve` also has a browser dashboard that
needs no Flutter.

See `docs/how-it-works.md` for the design and `docs/status.md` for what is and is not done.
