using System;
using System.Linq;
using UnityEditor;
using UnityEditor.Build;
using UnityEditor.Build.Reporting;
using UnityEngine;

public static class GameplayBotBuild
{
    public static void Run()
    {
        var target = NamedBuildTarget.Standalone;
        PlayerSettings.SetApplicationIdentifier(target, "com.tgts.gameplaybot." + PlayerSettings.productName.ToLowerInvariant().Replace(" ", "").Replace(":", "").Replace("&", ""));
        PlayerSettings.SetScriptingBackend(target, ScriptingImplementation.Mono2x);
        PlayerSettings.SetManagedStrippingLevel(target, ManagedStrippingLevel.Disabled);
        PlayerSettings.fullScreenMode = FullScreenMode.Windowed;
        PlayerSettings.defaultScreenWidth = 640;
        PlayerSettings.defaultScreenHeight = 360;
        PlayerSettings.runInBackground = true;
        PlayerSettings.SplashScreen.show = false;

        var scenes = Environment.GetEnvironmentVariable("BOT_SCENES").Split(';');
        var defines = (Environment.GetEnvironmentVariable("BOT_DEFINES") ?? "").Split(';').Where(d => d.Length > 0).ToArray();
        var report = BuildPipeline.BuildPlayer(new BuildPlayerOptions
        {
            scenes = scenes,
            locationPathName = Environment.GetEnvironmentVariable("BOT_APP"),
            target = BuildTarget.StandaloneOSX,
            targetGroup = BuildTargetGroup.Standalone,
            extraScriptingDefines = defines,
            options = BuildOptions.None
        });
        if (report.summary.result != BuildResult.Succeeded)
            throw new BuildFailedException("Gameplay bot build failed with " + report.summary.totalErrors + " errors");
        Debug.Log("[BOT] built " + report.summary.outputPath);
    }
}
