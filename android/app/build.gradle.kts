import java.io.File
import java.net.URI

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

val rootVersionFile = File(rootProject.projectDir.parentFile, "VERSION")
val defaultVersionName = if (rootVersionFile.isFile) rootVersionFile.readText().trim() else "1.0.0"
val appVersionName = (findProperty("HM_VERSION_NAME") as String?)?.takeIf { it.isNotBlank() }
    ?: System.getenv("HM_VERSION_NAME")?.takeIf { it.isNotBlank() }
    ?: defaultVersionName
val appVersionCode = (findProperty("HM_VERSION_CODE") as String?)?.toIntOrNull()
    ?: System.getenv("HM_VERSION_CODE")?.toIntOrNull()
    ?: 1
val serverUrl = (findProperty("HM_SERVER_URL") as String?)?.takeIf { it.isNotBlank() }
    ?: System.getenv("HM_SERVER_URL")?.takeIf { it.isNotBlank() }
    ?: "https://music.pleasedonthackme.ru"
val serverHost = runCatching { URI(serverUrl).host }.getOrNull() ?: "music.pleasedonthackme.ru"

val keystorePath = System.getenv("ANDROID_KEYSTORE_PATH") ?: ""
val keystorePass = System.getenv("ANDROID_KEYSTORE_PASS") ?: ""
val keyAliasEnv = System.getenv("ANDROID_KEY_ALIAS") ?: "homemusic"
val keyPass = System.getenv("ANDROID_KEY_PASS") ?: keystorePass

android {
    namespace = "ru.homemusic.app"
    compileSdk = 35

    defaultConfig {
        applicationId = "ru.homemusic.app"
        minSdk = 26
        targetSdk = 35
        versionCode = appVersionCode
        versionName = appVersionName

        buildConfigField("String", "SERVER_URL", "\"$serverUrl\"")
        buildConfigField("String", "SERVER_HOST", "\"$serverHost\"")
        manifestPlaceholders["serverHost"] = serverHost
    }

    signingConfigs {
        if (keystorePath.isNotBlank() && File(keystorePath).isFile) {
            create("release") {
                storeFile = File(keystorePath)
                storePassword = keystorePass
                keyAlias = keyAliasEnv
                keyPassword = keyPass
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro",
            )
            val rel = signingConfigs.findByName("release")
            if (rel != null) {
                signingConfig = rel
            }
        }
        debug {
            applicationIdSuffix = ".debug"
        }
    }

    buildFeatures {
        buildConfig = true
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.15.0")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("androidx.media:media:1.7.0")
    implementation("androidx.webkit:webkit:1.12.1")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.9.0")
}
