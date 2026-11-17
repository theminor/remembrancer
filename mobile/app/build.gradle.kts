import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
    id("org.jetbrains.kotlin.plugin.serialization")
}

// Local, untracked values (keystore, tailnet server): local.properties at
// project root, or environment for CI. Defaults are public-safe.
val localProps = Properties().apply {
    val f = rootProject.file("local.properties")
    if (f.exists()) f.inputStream().use { load(it) }
}
fun lp(key: String, default: String = ""): String =
    localProps.getProperty(key) ?: System.getenv(key) ?: default

android {
    namespace = "com.remembrancer.mobile"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.remembrancer.mobile"
        minSdk = 30
        targetSdk = 35
        versionCode = 1
        versionName = "0.2-core"
        buildConfigField("String", "DEFAULT_SERVER",
            "\"${lp("SERVER_URL", "http://100.0.0.1:8401")}\"")
    }

    signingConfigs {
        create("owner") {
            // Owner builds: point KEYSTORE_* at a private keystore (never in
            // the repo). Absent -> release falls back to the debug key so
            // casual builders still get an installable APK.
            val path = lp("KEYSTORE_PATH")
            if (path.isNotEmpty() && file(path).exists()) {
                storeFile = file(path)
                storePassword = lp("KEYSTORE_STORE_PASSWORD")
                keyAlias = lp("KEYSTORE_KEY_ALIAS")
                keyPassword = lp("KEYSTORE_KEY_PASSWORD")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            val owner = signingConfigs.getByName("owner")
            signingConfig = if (owner.storeFile != null) owner
                            else signingConfigs.getByName("debug")
        }
        debug { }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
    buildFeatures {
        compose = true
        buildConfig = true
    }
}

dependencies {
    val bom = platform("androidx.compose:compose-bom:2024.12.01")
    implementation(bom)
    implementation("androidx.activity:activity-compose:1.9.3")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.material:material-icons-extended")
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.ui:ui-tooling-preview")
    implementation("androidx.core:core-ktx:1.15.0")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.8.7")
    implementation("androidx.lifecycle:lifecycle-service:2.8.7")
    implementation("androidx.navigation:navigation-compose:2.8.5")
    implementation("androidx.datastore:datastore-preferences:1.1.1")
    implementation("androidx.work:work-runtime-ktx:2.10.0")
    implementation("org.jetbrains.kotlinx:kotlinx-serialization-json:1.7.3")
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    debugImplementation("androidx.compose.ui:ui-tooling")
}
