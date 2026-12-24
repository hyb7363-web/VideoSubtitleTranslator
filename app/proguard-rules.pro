# Vosk 通过 JNA 调用本地库,关闭混淆以保证类名不被重命名
-keep class org.vosk.** { *; }
-keep class com.sun.jna.** { *; }
