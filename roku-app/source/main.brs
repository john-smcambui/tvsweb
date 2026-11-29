' Ponto de entrada: só cria a tela SceneGraph. Toda a lógica fica em
' components/MainScene.brs e as chamadas HTTP em components/ApiTask.brs.

sub Main(args as Dynamic)
    print "[tvsweb] iniciando TV'sWEB"
    screen = CreateObject("roSGScreen")
    port = CreateObject("roMessagePort")
    screen.SetMessagePort(port)
    screen.CreateScene("MainScene")
    screen.Show()

    while true
        msg = wait(0, port)
        if type(msg) = "roSGScreenEvent" and msg.IsScreenClosed()
            print "[tvsweb] app fechado"
            return
        end if
    end while
end sub
