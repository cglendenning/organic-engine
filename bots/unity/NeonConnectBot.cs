using System.Collections;
using System.IO;
using UnityEngine;

/// <summary>Runs neon connect's own Short recorder in a built player instead of the Unity editor.</summary>
public sealed class NeonConnectBot : MonoBehaviour
{
    [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.SubsystemRegistration)]
    private static void ForgetSavedGame()
    {
        if (GameplayBot.Requested)
            PlayerPrefs.DeleteAll();
    }

    [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
    private static void Install()
    {
        if (GameplayBot.Requested)
            new GameObject("Gameplay Bot").AddComponent<NeonConnectBot>();
    }

    private IEnumerator Start()
    {
        AudioListener.volume = 0f;
        yield return null;
        yield return null;
        var recorder = new GameObject("Short Recorder").AddComponent<ShortRecorder>();
        recorder.game = FindFirstObjectByType<NeonConnectGame>();
        recorder.outputFolder = GameplayBot.Argument("-botOutput", null);
        recorder.clips = JsonUtility.FromJson<ShortCatalogue>(File.ReadAllText(GameplayBot.Argument("-botCatalogue", null))).clips;
        PlayerPrefs.SetInt("one_line_neon_complete_1_1", 1);
        recorder.Begin();
        while (!recorder.finished)
            yield return null;
        Debug.Log("[BOT] finished");
        Application.Quit(0);
    }
}
