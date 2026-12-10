-keepattributes *Annotation*
-keepclassmembers class ru.homemusic.app.HomeMusicBridge {
    @android.webkit.JavascriptInterface <methods>;
}
-keepclassmembers class * {
    @android.webkit.JavascriptInterface <methods>;
}
