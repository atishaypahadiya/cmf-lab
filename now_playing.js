// Prints which app is playing and whether it is, or with "toggle" plays or pauses it.
// Private, but macOS answers osascript without a permission, while a media key needs Accessibility.
function run(argv) {
  $.NSBundle.bundleWithPath('/System/Library/PrivateFrameworks/MediaRemote.framework/').load;
  if (argv[0] === 'toggle') {
    const togglePlayPause = 2;
    ObjC.bindFunction('MRMediaRemoteSendCommand', ['bool', ['int', 'id']]);
    const sent = $.MRMediaRemoteSendCommand(togglePlayPause, $());
    // It is delivered in the background, and lost without an error if this script ends first.
    delay(0.5);
    return JSON.stringify({ sent });
  }
  const request = $.NSClassFromString('MRNowPlayingRequest');
  const path = request.localNowPlayingPlayerPath;
  const known = path && !path.isNil() && path.client && !path.client.isNil();
  return JSON.stringify({ app: known ? ObjC.unwrap(path.client.bundleIdentifier) : null, playing: request.localIsPlaying });
}
