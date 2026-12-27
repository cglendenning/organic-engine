using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using Newtonsoft.Json;
using SqueakyMovers.Core;
using SqueakyMovers.Play;
using UnityEngine;

namespace SqueakyMovers.Filming
{
    /// <summary>
    /// Films whole new clips with the game's own film recorder: any level, played by its proof, with the real sound.
    /// The orders come from engine/rooms.py. Each is timed in a quick play without pictures first, so it fits a Short.
    /// </summary>
    public static class SqueakyMoversBot
    {
        const float LongestWhole = 20f, EndingSeconds = 14f, OpeningSeconds = 5.5f, FinishSeconds = 9f;
        const float FirstLook = 0.4f, CalmWait = 1.1f, Unevenness = 0.12f;
        static readonly float[] FastWaits = { 0.8f, 0.65f, 0.5f, 0.4f, 0.3f };

        sealed class Order
        {
            [JsonProperty(Required = Required.Always)] public string Id;
            [JsonProperty(Required = Required.Always)] public string Text;
            [JsonProperty(Required = Required.Always)] public int Level;
            [JsonProperty(Required = Required.Always)] public int Seed;
            /// <summary>whole, ending or cut.</summary>
            [JsonProperty(Required = Required.Always)] public string Style;
        }

        sealed class Orders
        {
            [JsonProperty(Required = Required.Always)] public string ClosingName;
            [JsonProperty(Required = Required.Always)] public string ClosingLine;
            [JsonProperty(Required = Required.Always)] public List<Order> Clips;
        }

        [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.BeforeSceneLoad)]
        static void WatchForProblems()
        {
            if (!GameplayBot.Requested) return;
            Application.logMessageReceived += (message, trace, type) =>
            {
                if (type == LogType.Exception && trace.Contains("SqueakyMovers.Filming")) Application.Quit(1);
            };
        }

        [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
        static void Begin()
        {
            if (!GameplayBot.Requested) return;
            var orders = JsonConvert.DeserializeObject<Orders>(File.ReadAllText(GameplayBot.Argument("-botCatalogue", null)));
            var recorder = new GameObject("Film").AddComponent<FilmRecorder>();
            recorder.Root = UnityEngine.Object.FindAnyObjectByType<GameRoot>();
            recorder.Book = new ClipBook { ClosingName = orders.ClosingName, ClosingLine = orders.ClosingLine };
            recorder.Clips = orders.Clips.Select(order => new Clip { Id = order.Id, Text = order.Text, Take = Plan(order) }).ToList();
            recorder.Font = Resources.Load<Font>("BotFont");
            recorder.TextShader = Resources.Load<Shader>("FilmText");
            recorder.ReadSound = ReadSound;
            recorder.Ffmpeg = GameplayBot.Argument("-botFfmpeg", "ffmpeg");
            recorder.OutputFolder = GameplayBot.Argument("-botOutput", null);
            recorder.Finished = () =>
            {
                Debug.Log("[BOT] finished");
                Application.Quit(0);
            };
            recorder.Begin();
        }

        static SoundData ReadSound(AudioClip clip)
        {
            var samples = new float[clip.samples * clip.channels];
            clip.LoadAudioData();
            if (!clip.GetData(samples, 0)) throw new FilmException($"Unity did not give the samples of {clip.name}");
            return new SoundData(samples, clip.channels, clip.frequency);
        }

        static Take Plan(Order order)
        {
            var level = LevelFile.Read(Resources.Load<TextAsset>(LevelPlan.ResourcePath(order.Level)).text);
            if (order.Style == "whole")
                foreach (var wait in FastWaits)
                {
                    var whole = Play(order, level, wait, true, out _);
                    if (Length(whole, level) <= LongestWhole) return whole;
                }

            var take = Play(order, level, CalmWait, false, out var tapTimes);
            var end = Length(take, level);
            if (order.Style == "cut" && end > OpeningSeconds + FinishSeconds + 1f)
                take.Moments = new List<Moment>
                {
                    new Moment { Tap = 0, After = FirstLook, Seconds = OpeningSeconds, Push = new[] { 0f, 0.15f } },
                    From(end - FinishSeconds, tapTimes),
                };
            else if (end > EndingSeconds) take.Moments = new List<Moment> { From(end - EndingSeconds, tapTimes) };
            return take;
        }

        static Moment From(float second, float[] tapTimes)
        {
            var tap = Array.FindLastIndex(tapTimes, time => time <= second);
            return new Moment { Tap = tap, After = second - tapTimes[tap], Push = new[] { 0.1f, 0.3f } };
        }

        /// <summary>The level's proof, tapped a little unevenly as a person would, filmed from the first tap to the win.</summary>
        static Take Play(Order order, Level level, float wait, bool fast, out float[] tapTimes)
        {
            var dice = new System.Random(order.Seed);
            var take = new Take { Level = order.Level, Wait = wait, Fast = fast, Moments = new List<Moment> { new Moment { After = FirstLook } } };
            tapTimes = new float[level.Proof.Count];
            for (var tap = 1; tap < tapTimes.Length; tap++)
            {
                take.Waits[tap] = wait * (1f + Unevenness * (float)(2 * dice.NextDouble() - 1));
                tapTimes[tap] = tapTimes[tap - 1] + take.Waits[tap];
            }
            return take;
        }

        /// <summary>Seconds from the first tap to the end of the win moment.</summary>
        static float Length(Take take, Level level)
        {
            var session = new PlaySession(level);
            var player = new ClipPlayer(take, session, session.Tick);
            var frames = 0;
            for (; !player.Ended; frames++) player.Advance();
            return frames * ClipPlayer.FrameSeconds;
        }
    }
}
