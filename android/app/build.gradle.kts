plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.plugin.compose")
}

android {
    namespace = "com.wingwatch.app"
    compileSdk = 36

    defaultConfig {
        applicationId = "com.wingwatch.app"
        minSdk = 24
        targetSdk = 36
        versionCode = (providers.gradleProperty("versionCode").orNull ?: "5").toInt()
        versionName = providers.gradleProperty("versionName").orNull ?: "4.11.0"
        // 服务器部署的默认后端地址（如 https://wingwatch.example.com）；构建时用 -ServerUrl 注入，留空则首次打开时手动填写或使用本机/局域网演示自动发现。
        val defaultServerUrl = (providers.gradleProperty("wingwatch.serverUrl").orNull ?: "").trim()
        val escapedServerUrl = defaultServerUrl.replace("\\", "\\\\").replace("\"", "\\\"")
        buildConfigField("String", "DEFAULT_SERVER_URL", "\"$escapedServerUrl\"")
    }

    signingConfigs {
        val ksPath = providers.gradleProperty("wingwatch.keystore").orNull
        if (!ksPath.isNullOrBlank()) {
            create("release") {
                storeFile = file(ksPath)
                storePassword = providers.gradleProperty("wingwatch.storePass").orNull ?: "wingwatch-demo"
                keyAlias = "wingwatch"
                keyPassword = providers.gradleProperty("wingwatch.storePass").orNull ?: "wingwatch-demo"
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.findByName("release")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    buildFeatures {
        compose = true
        buildConfig = true
    }

    packaging {
        resources {
            excludes += "/META-INF/{AL2.0,LGPL2.1}"
        }
    }
}

kotlin {
    compilerOptions {
        jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17)
    }
}

dependencies {
    implementation(platform("androidx.compose:compose-bom:2025.10.01"))
    implementation("androidx.activity:activity-compose:1.11.0")
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.ui:ui-graphics")
    implementation("androidx.compose.foundation:foundation")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.material:material-icons-core")
    testImplementation("junit:junit:4.13.2")
}
