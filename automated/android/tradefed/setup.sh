#!/bin/sh -x
# shellcheck disable=SC2154
# shellcheck disable=SC1091

. ../../lib/sh-test-lib
. ../../lib/android-test-lib

TEST_SUITE=""

usage() {
    echo "Usage: $0 [-s <CTS|VTS>]" 1>&2
    exit 1
}

while getopts ':s:' opt; do
    case "${opt}" in
        s) TEST_SUITE="${OPTARG}" ;;
        *) usage ;;
    esac
done


if echo "$ANDROID_VERSION" | grep aosp-master ; then
    JDK="openjdk-9-jre-headless"
else
    JDK="openjdk-8-jre-headless"
fi
REQUIRE_i386=false
PKG_DEPS="--no-install-recommends usbutils wget zip aapt python-pexpect"
if [ "${TEST_SUITE}" != "CTS" ]; then
    REQUIRE_i386=true
    PKG_DEPS="${PKG_DEPS} curl xz-utils python-lxml python-setuptools lib32z1-dev libc6-dev-i386 lib32gcc1 libc6:i386 libstdc++6:i386 libgcc1:i386 zlib1g:i386 libncurses5:i386 python-dev python-protobuf protobuf-compiler python-virtualenv python-pip"
fi

dist_name
case "${dist}" in
    ubuntu)
        if [ "${REQUIRE_i386}" = true ]; then
            dpkg --add-architecture i386
            apt-get update -q
        fi
        install_deps "${PKG_DEPS} ${JDK}"
        ;;
    *)
        error_msg "Please use Ubuntu for CTS or VTS test."
        ;;
esac

if [ "${SKIP_INSTALL_ADB}" != true ]; then
    install_latest_adb
fi
initialize_adb
if [ "${SKIP_ADB_ROOT}" != true ]; then
    adb_root
fi
