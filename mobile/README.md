# 桌宠待办（Android）

和桌宠配套的手机端：一屏待办、语音录入、三档优先级、截止前 30 分钟和 2 分钟各提醒一次，
通过局域网和电脑双向同步。

## 为什么不用现成的 App

试过把 Super Productivity 接进来：它的手机端没有对外的同步接口，优先级字段也写不进去
（Local REST API 的字段白名单里没有 `priority`），想加语音还得 fork 整个 Angular 工程。
自己写一个薄客户端反而更简单——只需要列表、闹钟和一次 HTTP。

## 结构

```
AndroidManifest.xml         权限、Activity、三个 Receiver
src/com/deskpet/todo/
  MainActivity.java         单屏 UI：列表、录入、语音、设置
  Task.java                 任务模型（和桌宠字段对齐，多 updatedAt）
  Store.java                SharedPreferences 里的一个 JSON 数组
  Sync.java                 POST /sync，合并、重算闹钟
  Alarms.java               两条闹钟的排与撤
  AlarmReceiver.java        到点发通知
  BootReceiver.java         开机重排闹钟 + 试一次同步
  PeriodicSyncReceiver.java 后台每 2 小时同步
res/mipmap-xxxhdpi/         图标（tools/make_icon.py 生成）
```

## 构建

不用 Gradle：`aapt2` 编译资源 → `javac` → `d8` → `zipalign` → `apksigner`。

需要：

- JDK 17+（`javac`、`keytool`）
- Android build-tools 34（`aapt2`、`d8`、`zipalign`、`apksigner`）
- Android platform 33（`android.jar`）
- 一个有 Pillow 的 Python（只用来生成图标、给 APK 塞 `classes.dex`）

改 `build.ps1` 顶部的三个路径，然后：

```powershell
powershell -ExecutionPolicy Bypass -File mobile\build.ps1
```

产物：`mobile/build/deskpet-todo.apk`（自签名，可直接侧载）。

## 两个踩过的坑

1. **d8 崩溃**：javac 11+ 会给内部类的 `this$0` 参数写一条 `MethodParameters`，其中
   `name_index` 是 0；d8（R8 3.x 和 8.x 都一样）读这个空名字时抛
   `NullPointerException: Cannot invoke "String.length()"`。
   `tools/strip_method_parameters.py` 在编译后把这条属性删掉，运行期无影响。
2. **aapt2 link 不生成 dex**：`classes.dex` 由 `tools/add_dex.py` 补进 APK，然后再
   `zipalign` + 签名（顺序不能反）。

## 版本

- minSdk 24（Android 7.0），targetSdk 33
- 无第三方依赖，UI 全部代码构建，APK 约 32 KB
