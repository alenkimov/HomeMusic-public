#!/usr/bin/env bash
set -euo pipefail

rm -rf /tmp/ios-work
mkdir -p /tmp/ios-work
cp -R /src/. /tmp/ios-work/
mkdir -p /tmp/ios-work/build

cat > /tmp/ios-work/build/Info-xtool.plist <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>CFBundleDevelopmentRegion</key>
	<string>ru</string>
	<key>CFBundleDisplayName</key>
	<string>HomeMusic</string>
	<key>CFBundleShortVersionString</key>
	<string>${HM_VERSION_NAME}</string>
	<key>CFBundleVersion</key>
	<string>${HM_VERSION_CODE}</string>
	<key>HMServerScheme</key>
	<string>${HM_SERVER_SCHEME}</string>
	<key>HMServerHost</key>
	<string>${HM_SERVER_HOST}</string>
	<key>ITSAppUsesNonExemptEncryption</key>
	<false/>
	<key>NSPhotoLibraryAddUsageDescription</key>
	<string>Сохранение обложек и изображений из HomeMusic</string>
	<key>CFBundleIcons</key>
	<dict>
		<key>CFBundlePrimaryIcon</key>
		<dict>
			<key>CFBundleIconFiles</key>
			<array>
				<string>AppIcon60x60</string>
				<string>AppIcon</string>
			</array>
			<key>UIPrerenderedIcon</key>
			<true/>
		</dict>
	</dict>
	<key>CFBundleIcons~ipad</key>
	<dict>
		<key>CFBundlePrimaryIcon</key>
		<dict>
			<key>CFBundleIconFiles</key>
			<array>
				<string>AppIcon83.5x83.5</string>
				<string>AppIcon76x76</string>
				<string>AppIcon60x60</string>
				<string>AppIcon</string>
			</array>
			<key>UIPrerenderedIcon</key>
			<true/>
		</dict>
	</dict>
	<key>UIApplicationSceneManifest</key>
	<dict>
		<key>UIApplicationSupportsMultipleScenes</key>
		<false/>
		<key>UISceneConfigurations</key>
		<dict>
			<key>UIWindowSceneSessionRoleApplication</key>
			<array>
				<dict>
					<key>UISceneConfigurationName</key>
					<string>Default Configuration</string>
					<key>UISceneDelegateClassName</key>
					<string>HomeMusic.SceneDelegate</string>
				</dict>
			</array>
		</dict>
	</dict>
	<key>UIBackgroundModes</key>
	<array>
		<string>audio</string>
	</array>
	<key>UILaunchScreen</key>
	<dict/>
	<key>UIUserInterfaceStyle</key>
	<string>Dark</string>
	<key>UIStatusBarStyle</key>
	<string>UIStatusBarStyleLightContent</string>
	<key>DTPlatformName</key>
	<string>iphoneos</string>
	<key>DTPlatformVersion</key>
	<string>26.0</string>
	<key>DTSDKName</key>
	<string>iphoneos26.0</string>
	<key>DTXcode</key>
	<string>2600</string>
	<key>UIDesignRequiresCompatibility</key>
	<false/>
	<key>UISupportedInterfaceOrientations</key>
	<array>
		<string>UIInterfaceOrientationPortrait</string>
		<string>UIInterfaceOrientationLandscapeLeft</string>
		<string>UIInterfaceOrientationLandscapeRight</string>
	</array>
	<key>UISupportedInterfaceOrientations~ipad</key>
	<array>
		<string>UIInterfaceOrientationPortrait</string>
		<string>UIInterfaceOrientationPortraitUpsideDown</string>
		<string>UIInterfaceOrientationLandscapeLeft</string>
		<string>UIInterfaceOrientationLandscapeRight</string>
	</array>
	<key>UIViewControllerBasedStatusBarAppearance</key>
	<true/>
	<key>WKAppBoundDomains</key>
	<array>
		<string>${HM_SERVER_HOST}</string>
	</array>
	<key>CFBundleURLTypes</key>
	<array>
		<dict>
			<key>CFBundleTypeRole</key>
			<string>Editor</string>
			<key>CFBundleURLName</key>
			<string>ru.homemusic.app</string>
			<key>CFBundleURLSchemes</key>
			<array>
				<string>homemusic</string>
			</array>
		</dict>
	</array>
</dict>
</plist>
EOF

python3 - <<'PY'
import plistlib
p = "/tmp/ios-work/build/Info-xtool.plist"
with open(p, "rb") as f: d = plistlib.load(f)
alts = {
    f"Alt-{i}-{c}": {"CFBundleIconFiles": [f"Alt-{i}-{c}"], "UIPrerenderedIcon": True}
    for i in ("plectrum", "resonance", "crystal", "overlap", "spirit")
    for c in ("green", "blue", "orange", "lavender", "pink", "mono", "red", "gold", "cyan", "indigo")
    if not (i == "plectrum" and c == "green")
}
d["CFBundleIcons"]["CFBundleAlternateIcons"] = alts
d["CFBundleIcons~ipad"]["CFBundleAlternateIcons"] = alts
with open(p, "wb") as f: plistlib.dump(d, f, sort_keys=False)
PY

cd /tmp/ios-work
xtool dev build -c release --ipa
python3 - <<'PY'
import struct, sys, zipfile

ipa_path = "/tmp/ios-work/xtool/HomeMusic.ipa"
with zipfile.ZipFile(ipa_path, "r") as zf:
    names = set(zf.namelist())
    for req in ("Payload/HomeMusic.app/Alt-plectrum-blue@2x.png", "Payload/HomeMusic.app/Alt-spirit-lavender@3x.png"):
        assert req in names, f"Missing alternate icon in IPA: {req}"
    binary = zf.read("Payload/HomeMusic.app/HomeMusic")

_, _, _, _, ncmds, _, _, _ = struct.unpack_from("<IIIIIIII", binary, 0)
off = 32
sdk_major = 0
for _ in range(ncmds):
    cmd, cmdsize = struct.unpack_from("<II", binary, off)
    if cmd == 0x32:
        _, minos, sdk, _ = struct.unpack_from("<IIII", binary, off + 8)
        sdk_major = sdk >> 16
        print(f"Verified Mach-O LC_BUILD_VERSION: minos={minos>>16}.{(minos>>8)&0xff}.{minos&0xff} sdk={sdk>>16}.{(sdk>>8)&0xff}.{sdk&0xff}")
    off += cmdsize

if sdk_major < 26:
    print(f"ERROR: Expected Mach-O sdk >= 26 for iOS 26 Liquid Glass, got {sdk_major}", file=sys.stderr)
    sys.exit(1)
PY
cp -f /tmp/ios-work/xtool/HomeMusic.ipa /out/HomeMusic.ipa
ls -lh /out/HomeMusic.ipa
